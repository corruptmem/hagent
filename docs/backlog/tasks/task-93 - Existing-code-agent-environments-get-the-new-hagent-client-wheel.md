---
id: TASK-93
title: Existing code agent environments get the new hagent client wheel
status: Done
assignee:
  - '@builder'
created_date: '2026-12-01 12:46'
updated_date: '2026-12-01 21:20'
labels:
  - code-first
dependencies: []
priority: high
ordinal: 136000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Each code agent builds its environment from its own approved copy of the template lock. That copy pins the hash of the hagent client wheel at /opt/hagent/wheels/. An app update that changes the client (for example TASK-84 adds the hagent CLI) does not change the approved copies, so existing agents keep the old client. Since 0.5.12, code.test_invoke and python.run are gone from the turn tools, and existing agents have no hagent program, so they cannot test-invoke their code. The client wheel is app-owned and trusted: the app must keep it current in every agent environment.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 At app start (and when the bundled wheel changes), each code agent whose approved lock pins an older hagent wheel hash gets the hash updated in its approved copy (only the hagent entry; other pins unchanged), committed as operator, and its environment rebuilt; a failed rebuild keeps the old environment and records env_build_failed
- [x] #2 The update does not count as a package request and needs no approval; it is recorded as an event and shown in the agent's chat as an app note
- [x] #3 Tests: an agent with an old pinned hash gets the new hash and a rebuild; an agent already current is not rebuilt; other pins and a pending package request are not disturbed
- [x] #4 Docs and CHANGELOG describe it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. code/wheel.py: pure helpers lock_entry() and set_lock_hash(); update_lock() uses them.
2. EnvService.update_client(agent_id): under the build lock, take the hagent entry of the template lock, swap only that hash in the approved lock, build; approve with the event client_updated (change line) on success, store.failed (env_build_failed) on failure; fire on_built so the worker reloads.
3. RequestDecisions.update_clients(): for each code agent, under the request lock, skip an agent with an applying package request, run update_client, then render env/ as operator (repos sync) after the lock.
4. RequestsComponent.scan(): call update_clients() after interrupted() and before the intake and auto-apply.
5. client_updated joins UPDATE_KINDS: next turn prompt and chat show it; frontend labels it App note.
6. Tests (old hash -> build, current -> no build, failed build, pending kept, applying skipped, helpers), docs/api.md, design-code-first 10.3, CHANGELOG.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built the client wheel update.
- code/wheel.py: lock_entry() and set_lock_hash(). update_lock() uses set_lock_hash().
- EnvService.update_client(): the target is the hagent entry of the packaged template lock, not wheel_hash(), because client/ is not in the image. Only that hash line changes. A lock with no single entry for the template file name (another client version) stays as it is (no_entry, logged).
- Success: store.approve() writes env_built and client_updated in one transaction; on_built listeners fire, so the warm worker reloads. Failure: store.failed() with the new digest (env_build_failed); the approved copy and the environment stay; the next start tries again.
- RequestDecisions.update_clients() runs in RequestsComponent.scan() after interrupted() (the digest check of an interrupted package change must see the old files) and before the intake and auto-apply. It holds the request lock of the agent and skips an agent with an applying package request (busy). A pending request stays pending; its later apply locks from the updated copy. The env/ render (repos sync, author operator) runs after the request lock, because the intake runs under the repo lock and takes the request lock.
- client_updated joins UPDATE_KINDS: the next turn prompt and the chat transcript show its change line. The frontend labels it App note.
- Trade-off: the request lock is held during the build, so an agent commit at app start can wait for the build of that agent.
- Limit: scan() runs only at app start. With the code_agents setting off at start, the update waits for the next start.
- Tests: test_code_package_requests.py (old hash -> new hash and one build, current -> no build, failed build keeps old files, pending request kept, applying request skipped), test_code_library.py (helpers), Transcript.test.tsx (app note).

Correction: lock_entry() and set_lock_hash() live in envs/files.py, not code/wheel.py. An import from hagent_app.code in envs.service made an import cycle (test_import_cycles). wheel.update_lock() keeps its own code.

Checked the live risk: since the hagent block entered the template lock, only its hash line changed (git log -p on the template lock), and client/pyproject.toml never changed its dependencies. So a hash-only swap matches the wheel. Added backend tests: a client_updated event reaches the turn prompt as an update entry (test_code_conversation.py) and the transcript as a source (test_code_transcript.py). Fixed stale text in envs/files.py, code/conversation.py and design-code-first 8. Full mise run check: green (4187 passed, 11 skipped; frontend 477; integration 74 + 15).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
At app start, the app writes the hash of the bundled client wheel into the hagent entry of each code agent's approved lock, rebuilds the environment, commits env/uv.lock as operator and records client_updated (shown as an app note). A failed build keeps the old lock and environment. Independent review approved with no findings. Full check on impl2: 4190 passed. Released in 0.5.13.
<!-- SECTION:FINAL_SUMMARY:END -->
