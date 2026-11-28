---
id: TASK-66.5
title: 'Client library and channel with scope, budget and audit'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 16:57'
labels:
  - code-first
dependencies:
  - TASK-66.4
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: high
type: feature
ordinal: 82000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Generate the `hagent` client library from the tool registry and serve its calls over the worker pipes through the tool executor (design section 10). Include `llm.ask` and `llm.decide` through the meter and the guard. The agent ID and invocation ID come from the channel only.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 For each tool, a test proves that an out-of-scope call from Python never reaches HA or the store
- [ ] #3 A call outside an active invocation fails with `no_invocation`; a call that needs approval fails with `approval_required`
- [ ] #4 LLM and decision calls respect the model allowlist, the price limits, the per-invocation call limit and the daily budget
- [ ] #5 The audit log records each call with the origin `code` and the invocation ID
- [ ] #6 A test proves that the sandbox environment holds no HA token, API key, link secret or push secret
- [ ] #7 A test proves that a call from Python to a tool that needs approval fails with `approval_required` and reaches neither HA nor the approval queue
- [ ] #8 The app passes the channel pipes with pass_fds and gives their fd numbers to the bootstrap as an argument (no fixed fd numbers)
- [ ] #9 The app checks the 4-byte frame length against 4 MiB before it reads the body, and stops the worker with frame_size on an oversized frame; a test with a hostile length proves that the app reads no body
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Channel: CallFrame (seq, tool, args; extra forbidden) from the worker and call_result from the app. The app caps its call_result frames (result_too_large).
2. Bootstrap: one call function under a lock; an active flag that the main loop clears under the same lock before it sends the result. It registers the channel as the module _hagent_channel for the library.
3. Worker: call frames go to a queue of the active invocation. Worker.invoke handles each call in the invocation task, so the guard and current_invocation of the router apply. A well-formed call with no active invocation gets no_invocation. Other unrequested frames still stop the worker (protocol).
4. Tools: llm.ask and llm.decide (subclasses of self.ask_model and self.decide, group llm, only for code agents). CODE_TOOLS: the set that Python may call, enforced in the app (ToolExecutor.for_code). ToolContext.origin. Origin code: approval_required with no gate call, and an audit row for each call.
5. Migration 1420: tool_audit.origin. AuditCall and AuditEntry carry it. Upgrade test.
6. Runtime: a per-invocation call handler (code/calls.py) with the tool call limit and the model call limit of WorkerLimits (500 and 10). RuntimeParts gets the executor. CodeComponent gets the tools component.
7. Client library: package hagent in client/ (uv workspace member), generated module from the registry (CODE_TOOLS) with a generator in the app and a drift test. Invocation and Result models exported; the entry argument stays a dict.
8. Wheel: reproducible build in the image; the base template pins hagent; uv sync --frozen --no-build works with it.
9. Tests for each AC; docs/api.md and design-code-first; mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the TASK-66.4 review (N4): a partial frame between invocations (a header and some bytes after the return) makes the next invocation fail with frame_invalid, and the worker stops. A full unrequested frame stops the worker at once (protocol). The worker can hurt only its own agent. Optional with the call and call_result frames: stop the worker when a frame header arrives while no invocation runs.

Built (commits e932052, d4b7dcd, 7c1feb0, 135a9be):
- Channel: CallFrame (seq, tool, args; extra forbidden, so a frame with agent_id or invocation_id is frame_invalid) and call_result. A reply above 4 MiB becomes result_too_large.
- Bootstrap: _hagent_channel.call under a lock, with an active flag. The main loop clears the flag and sends result/error under the same lock. A call outside an invocation gets no_invocation from the bootstrap with no frame.
- Worker: the reader puts a call of the active invocation in a slot. Worker.invoke runs the handler in the invocation task, so the router guard and current_invocation apply. A raw call frame between invocations gets no_invocation and never reaches the handler. A second call before the reply is a protocol stop. A worker stop during a call cancels the call; the executor shields its audit finish. An exception of the handler becomes call_failed.
- Executor: CODE_TOOL_NAMES (ha.* 7, knowledge.* 5, llm.ask, llm.decide, output.set, peer.list, peer.send). for_code() knows only these: any other tool is unknown_tool, also with its group on. ToolContext.origin. For origin code: approval_required with no gate call, and an audit row for each call, also reads. refuse() records a refusal at a call limit.
- llm.ask and llm.decide: subclasses of self.ask_model and self.decide, group llm, available only for kind code, approval_refs to the self tools.
- WorkerLimits.tool_calls (500, tool_call_limit) and model_calls (10, model_call_limit), counted in code/calls.py (CodeCalls). guardrails.max_model_calls, price limits and the daily budget come from the existing guard and meter.
- Migration 1420: tool_audit.origin (NULL or 'code'). AuditCall/AuditEntry/inspect rows carry it. The changes view now leaves out permitted rows with level read (only code makes such rows).
- Client library: client/ (uv workspace member, package hagent). Generated modules ha, knowledge, llm, output, peer and _models (python -m hagent_app.code.library); hand-written _call (ToolError, UNSET), types (Invocation, Result), files.write_atomic.
- Wheel: hagent_app.code.wheel builds it with fixed bytes (stored, 1980 dates, mode 0644, own METADATA/WHEEL/RECORD), because uv build writes its version into WHEEL (host uv 0.10.12 and mise uv 0.13 differ). The image writes /opt/hagent/wheels/hagent-0.0.0-py3-none-any.whl and asserts its hash is in the template lock. Template: dependency hagent with a path source; uv.lock pins path and hash (lock made with uv 0.13 lock --no-build, then the path rewritten; the other 37 pins did not change). --lock refreshes the hash.
- Frontend: types, form bounds, help and fixture for the two worker fields. docs/api.md (worker fields, Client library section, audit origin, changes view), design-code-first 9.2, 9.4, 10.1-10.3, design.md audit, AGENTS.md layout.

Tests:
- test_code_calls.py (117): every scope case of test_tool_executor for a code tool, run with origin code through CodeCalls (approval_unavailable cases become approval_required); coverage assertion that each code tool has a case (peer.list has its own identity test); non-code tools refused; identity args refused for each code tool; approval_required with a spy gate and a turn control; audit for reads; both call limits; flag off; real-worker tests: a read and a denied read, approval_required (gate untouched, no HA command), no_invocation from a thread plus a raw frame between invocations (worker stays, no audit row), model calls see the router guard, out-of-scope write, decide, sandbox env holds no secret.
- test_code_llm.py (7): real meter and guard: allowlist, price limit, max_model_calls per invocation over two invocations, worker.model_calls over both tools, daily budget, provider_calls carry the invocation ID.
- test_code_library.py (20): generator drift and ruff, one function per code tool, client validation/UNSET/ToolError/no_channel, types, write_atomic, frame identity fields, hostile length (body stays unread) and a real worker with a hostile header (frame_size), second call (protocol), result_too_large, unavailable, call_failed, wheel bytes stable and RECORD valid, --lock.
- test_migration_1420.py, test_inspect (changes view), test_code_envs template test (path and hash).

Evidence:
- mise run check (TMPDIR=/dev/shm/hagent-66-5): exit 0. 2876 passed, 8 skipped; integration 51 and 10; frontend 397.
- Image local/hagent:task-66.5 built with package-app.sh; the wheel in it has the hash of the template lock of that commit. Root run in the image (docker run --init, seccomp and AppArmor unconfined): code, library, llm, runtime, envs and migration tests, 218 passed, 1 skipped (HAGENT_TEMPLATE_ENV).
- Manual: uv 0.13 sync --frozen --no-build with the builder flags installs a path-sourced wheel and pydantic.

Decisions and open points for the lead:
- The entry function still gets a plain dict; hagent.Invocation.model_validate gives the typed form (design 9.2 said 66.5 adds the typed Invocation). Changing the argument would break 66.4 code and tests.
- Invocation is one model with a Literal kind, not a discriminated union per kind.
- sandbox.run is not a code tool: it writes the old analysis workspace. Design 9.4 says code calls sandbox.run; that needs a decision.
- output.set needs tools.self and the peer tools need tools.peer, as for a turn; llm.* are on for each code agent.
- Module names follow the tool groups (output, peer), not the design example (outputs, peers, history).
- Each library change changes the wheel hash. An agent with an older approved lock keeps its build, but a new build of it fails on the hash until the operator approves a new lock (TASK-66.9). Also a delete of /data/envs would expose this.
- A call from a background thread during the next invocation counts for that invocation (same agent, same scope).
- The image was built before commit 135a9be; the image check passed for the hash of its commit. The end-to-end run of the real template with hagent in the image did not run (network download of the full template).
<!-- SECTION:NOTES:END -->
