---
id: TASK-85
title: The Changed column shows code changes of code agents
status: Done
assignee:
  - '@claude'
created_date: '2026-12-01 00:53'
updated_date: '2026-12-01 04:52'
labels:
  - code-first
  - frontend
dependencies: []
priority: medium
ordinal: 128000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The agents list shows 'Changed' from agents.updated_at, which moves only on definition, name and enable changes. A code agent changes itself by committing to its repository (git.commit through repos/agent_git.py commit, author = the agent), so the column stays old while the agent rewrites its code. Fix: record the time of the last commit by the agent (not the app's brain or operator commits) and show the later of that and updated_at. Also show it in the agent detail view next to the definition version, with the short SHA.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 After an agent commit, the agents list shows that time in Changed; a test covers the API field
- [x] #2 App brain commits (.hagent history) and operator renders of core.toml/OPERATOR.md do not move it, but operator definition changes still do
- [x] #3 The agent detail view shows the last code commit time and short SHA for code agents
- [x] #4 The value survives an app restart (stored, or read from git at start)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration 1490: agents.code_commit_at and code_commit_sha.
2. store.record_code_commit; agent_git.commit calls it after a new commit by the agent. Brain (app) and operator commits do not go through it.
3. Agent.changed_at = later of updated_at and code_commit_at; API adds changed_at and code_commit.
4. Agents list Changed column uses changed_at; the agent page shows the commit time and short SHA next to the version.
5. Tests (API, restart, brain/operator commits, frontend), docs/api.md, CHANGELOG.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented in e6ca523.
- Migration 1490 adds agents.code_commit_at and code_commit_sha (stored, so the value survives a restart: AC4).
- agent_git.commit calls store.record_code_commit after a new commit by the agent. commit_brain (app) and the operator sync do not go through it (AC2). A definition change still moves updated_at.
- Agent.changed_at is the later of updated_at and code_commit_at. agent_json adds changed_at and code_commit {sha, at}; docs/api.md describes them.
- AgentsList shows changed_at in Changed (AC1). AgentEditor shows 'code commit <ago> <short SHA>' next to 'Version N' (AC3).
- Tests: app/tests/test_code_commit_time.py (API field, no-op commit, restart, brain and operator commits), AgentsList and AgentEditor vitest cases.
- Migration tests 1390-1480 used store.create_agent on an old schema, which now fails on the read-back. They now use helpers.agents.old_agent (plain SQL), as tests 1300-1370 already do.
- No change event goes out on an agent commit, so an open agents list shows the new time after its next fetch.
- mise run check passes. CHANGELOG has an Unreleased entry.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2. Agent commits set code_commit_at/sha (migration 1490); the agents list uses changed_at; the agent page shows the commit. Limitation: an open list updates on its next fetch.
<!-- SECTION:FINAL_SUMMARY:END -->
