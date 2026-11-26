---
id: TASK-65
title: Agent-defined output freshness and answer checks
status: To Do
assignee: []
created_date: '2026-11-26 01:38'
labels:
  - app
  - rules
  - turns
dependencies:
  - TASK-64
ordinal: 76000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
User request (2026-11-26): an agent should be able to define its own safeties so that it never forgets to update outputs and lets them go stale: by structured output, a template, or explicit setting. Live case: the occupancy main rule answered every event for 11 hours without writes. hagent enforces what the agent declares; the agent cannot switch a check off silently (versioned pipeline item, visible to the user).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Freshness: each managed output can declare max_age_seconds; without a write or confirmation in that time hagent marks it stale (attribute, or unavailable if declared) and invokes the agent with a system invocation that names the stale outputs; tests
- [ ] #2 Confirmation: output.set accepts an unchanged value as a confirmation (no HA state change, last_confirmed updated); rules can confirm in writes
- [ ] #3 Answer checks: the agent defines checks (versioned pipeline items) with a match on the invocation and a requirement: a list or pattern of output keys that must be set or confirmed, or a template over the answer's writes and the output states
- [ ] #4 A rule answer that fails a check counts as a decline (the next handler or the fallback gets the invocation) and shows in rule statistics; a model turn that fails gets a Pydantic AI ModelRetry naming what is missing, then fails if still incomplete
- [ ] #5 Structured output mode: an agent can declare that its turn result must contain a listed set of outputs; Pydantic AI validates the schema (native output, TASK-63) and hagent writes the values
- [ ] #6 Docs, skill text and tests, including that a check never lets a write outside scope through
<!-- AC:END -->
