---
id: TASK-66.5
title: 'Client library and channel with scope, budget and audit'
status: Done
assignee:
  - '@claude'
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 17:48'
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
- [x] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [x] #2 For each tool, a test proves that an out-of-scope call from Python never reaches HA or the store
- [x] #3 A call outside an active invocation fails with `no_invocation`; a call that needs approval fails with `approval_required`
- [x] #4 LLM and decision calls respect the model allowlist, the price limits, the per-invocation call limit and the daily budget
- [x] #5 The audit log records each call with the origin `code` and the invocation ID
- [x] #6 A test proves that the sandbox environment holds no HA token, API key, link secret or push secret
- [x] #7 A test proves that a call from Python to a tool that needs approval fails with `approval_required` and reaches neither HA nor the approval queue
- [x] #8 The app passes the channel pipes with pass_fds and gives their fd numbers to the bootstrap as an argument (no fixed fd numbers)
- [x] #9 The app checks the 4-byte frame length against 4 MiB before it reads the body, and stops the worker with frame_size on an oversized frame; a test with a hostile length proves that the app reads no body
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

Second round (after the advisor check; commits 0f81019, and the test commit after it):
- Fixed: llm.ask and llm.decide named only self.ask_model and self.decide as approval refs, so approval.tools ["self"] or ["self.*"] did not hold them. They now also name the self group. test_the_llm_tools_meet_the_approval_rules_of_the_self_tools runs them through the gated executor (h.executor with a spy gate) with origin code: approval_required, gate untouched. A definition accepts approval refs of known groups that are on only, so an llm ref is refused and a self ref needs tools.self on.
- Real builder end to end: image local/hagent:task-66.5 rebuilt at 0f81019. As root in it, EnvBuilder.build of the real base template (uv sync, verify, compile, sandbox import check of each top-level module, hagent included) passed: build b-ecfa60f00830a594-f52f8b82 with hagent in site-packages. With HAGENT_TEMPLATE_ENV set to it, the opt-in tests ran: test_the_base_template_ships_the_client_library (worker imports hagent from /env, ha.get_state works, audit origin code) and the 66.4 template test. 151 passed, 0 skipped.
- Fixed a flaky test: test_a_second_call_before_the_reply_stops_the_worker failed once under load in mise run check (the first reply left before the app read frame 2). A slow fake executor now keeps the first call running.
- The client site copy of the test helpers goes at exit (atexit).
- Tool lists: all pipeline listings use available(), so llm.* do not show for pipeline agents. One visible change: a pipeline model handler that names llm.ask now gets tool_off, not unknown_tool.
- Final mise run check (TMPDIR=/dev/shm/hagent-66-5): exit 0. 2882 passed, 9 skipped; integration 51 and 10; frontend 397.

AC map:
- #1 flag off: test_with_code_agents_off_no_call_reaches_the_executor, test_a_pipeline_call_keeps_its_audit_and_approval_path, test_the_llm_tools_are_off_for_pipeline_agents (test_code_calls.py); the router refusal tests of 66.4 stay green.
- #2 each tool out of scope: test_an_out_of_scope_call_from_code_never_reaches_ha_or_a_store (all scope cases of each code tool, origin code), coverage check test_each_code_tool_has_an_out_of_scope_case_from_code, peer.list in test_peer_list_from_code_uses_the_invocation_agent, real-worker test_python_calls_a_tool_through_the_channel and test_an_out_of_scope_write_from_python_never_reaches_ha, non-code tools in test_a_tool_outside_the_code_set_fails_with_unknown_tool.
- #3 no_invocation and approval_required: test_a_call_after_the_return_gets_no_invocation (thread and raw frame), test_a_call_that_needs_approval_fails_and_never_reaches_the_gate.
- #4 allowlist, price, per-invocation limit, daily budget: test_code_llm.py (7 tests, real meter and guard), test_the_model_call_limit_of_one_invocation, test_python_model_calls_meet_the_worker_limit_and_the_guard.
- #5 audit origin and invocation ID: assertions in the #2 tests, test_the_audit_log_records_each_call_from_code_also_a_read, test_migration_1420.py, test_changes_view_leaves_out_the_reads_of_code.
- #6 no secrets: test_the_sandbox_environment_holds_no_secret (environment keys are SANDBOX_ENV, WORKER_ENV and PWD=/repo from bwrap --chdir; no secret value in the environment or argv).
- #7 approval from Python: test_python_gets_approval_required_and_nothing_reaches_ha_or_the_gate, plus the llm approval test above.
- #8 pass_fds and --channel: built in TASK-66.4 (worker._spawn); the argv test of test_code_runtime.py asserts --channel 11,12 from the given descriptors.
- #9 frame length first: test_a_hostile_length_stops_before_the_app_reads_the_body (body bytes stay unread) and test_a_worker_that_sends_a_hostile_length_stops_with_frame_size (real worker).

Fix round of the review (commit da5a0e9):

- B1: `_on_call` stops the worker (`protocol`) on a call frame while no invocation runs. The bootstrap checks its flag under its lock, so only a raw frame gets there. `_reply` checks the write buffer after each write. Above `WRITE_BUFFER_CAP` (2 x MAX_FRAME, 8 MiB) the worker stops with the new limit name `reply_buffer`. Tests: a real worker with a blocked `_recv` and a thread flood between invocations stops on the first frame with a buffer under 64 KiB. A real worker that sends calls in an invocation and never reads stops with `reply_buffer` (the test lowers the cap to 4096).
- S1: `read_frame` walks the free JSON values (`CallFrame.args`, `ResultFrame.value`) after validation and refuses NaN, Infinity and overflow such as 1e999 (`frame_invalid`). The pydantic parser accepts all three, also with `allow_inf_nan=False`. A NaN return of the library never reaches the channel: the bootstrap marks it unserialisable. So the TASK-66.4 test of a raw NaN result frame now expects `frame_invalid` in place of `invalid_result`/`non_finite`. New module `json_text.dumps` writes with `allow_nan=False` and maps each non-finite float to null. Used by the audit log, `code/records`, `router/store`, `outputs/store`, `turns/history`, and the inspect and chat API renders. Checked the other `json_response` sites: they return config, specs or the stores above, so they get no NaN after these writers. Tests: frame cases for each frame type, a real-worker NaN call frame, an audit round trip, and `test_json_text`.
- S3: `CodeCalls` writes an audit row only for the first refusal of each limit in an invocation. Later refusals return the same error with no row. A stop would break the model limit case, where other tools still run. Test: 20 `llm.ask` and 50 `peer.list` past the limits give one row per limit.
- S2: TASK-66.16 tracks the retention. Design 10.2 names it.
- N7: `_serve` waits for a cancelled handler with `asyncio.wait({handler})`, so an outer cancel is not lost.
- N1, N4: docs/api.md states the behaviour of background threads. Design 9.1 records the deferral of the typed contract, 9.4 states that code has no path to a child process, 10.3 states that `llm.ask` returns text.
- N3: a note on TASK-66.6.
- Not done: a follow-up task for the typed `Invocation` (review N5). The brief asked only for the 9.1 text.

Correction to the S1 sweep (commit after da5a0e9): model tool arguments go through `pydantic_core.from_json`, which keeps NaN and Infinity. So the turn path can also store such numbers. This was there before TASK-66.5. Checked and switched to `json_text.dumps`: `scheduler/store._json` (schedule data), `approvals/service` (request and diff), `backtest/store._dump`, `rules/stage` and `router/store` (handler chain), `pipeline/store` (definition versions). Checked with no change: `knowledge/history._short` (a text summary), `manage/writer._text` (a compare text), `workspace/output` (file content, not an API body), and the stores of fixed sets (rule sources, store IDs, prices). The other `json_response` sites were not each opened. They return values that the writers above store. The reply_buffer test now waits 1 s after the two calls that write audit rows, so a slow database cannot turn the stop into `protocol`.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Agent Python now calls tools through the generated hagent client library over the worker channel, behind the code_agents flag. The app serves 17 code tools (ha, knowledge, llm.ask, llm.decide, output.set, peer.list, peer.send) through the existing tool executor and its scope checks; the agent and invocation IDs come from the channel only. Calls that need approval fail with approval_required and never reach the gate; calls outside an invocation fail with no_invocation (a raw call frame between invocations stops the worker). Model calls follow the allowlist, prices, per-invocation and daily budgets, plus worker.tool_calls and worker.model_calls. Every call gets an audit row with origin code (migration 1420); one row per limit per invocation. The channel checks the frame length first, refuses non-finite numbers in every frame and caps unread replies (reply_buffer). The hagent wheel is built with fixed bytes, ships in the image and is pinned in the base template. Verified: mise run check (2907 app, 61 integration, 397 frontend tests), the base template build with hagent as root in the image, an independent review (1 blocking: unbounded app buffer, fixed) and a re-review (accept). Follow-ups: TASK-66.16 (audit retention), TASK-67 (non-finite numbers at the executor entry), typed Invocation noted on TASK-66.6.
<!-- SECTION:FINAL_SUMMARY:END -->
