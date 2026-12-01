---
id: TASK-84
title: 'hagent CLI in the sandbox over a channel, with a shared skill'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-01 00:47'
updated_date: '2026-12-01 12:25'
labels:
  - code-first
  - tools
dependencies: []
priority: high
ordinal: 127000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-12-01: replace the custom turn tools python.run and code.test_invoke (and any other hagent tool worth exposing to scripts) with one command-line program, hagent, inside the sandbox. Commands from the built-in run_command get a channel to the app, so the agent uses the built-in Shell tool for everything. Each CLI subcommand sends one request over the channel; the app runs it through the tool executor (scope, approval rules, shadow mode, budget, audit) exactly as a tool call. Defaults are safe: writes are dry runs unless --live; a shadow agent stays in shadow; a call that needs approval fails. Subcommands at least: ha state/history/services/call, output set, llm ask/decide, invoke (run the entry function on a synthetic or recorded invocation, as code.test_invoke), logs (invocations, read, errors), knowledge search. hagent --help lists every subcommand with a one-line description; hagent <cmd> --help gives arguments, defaults, the live/dry-run rule and an example; output is JSON on request (--json). Ship a skill (hagent-cli) that explains the CLI, its safety defaults and common workflows; load it for every code agent as a read-only app skill until the shared skill repository (TASK-66.12) exists, then move it there.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 run_command processes get a channel; every CLI request goes through the tool executor and writes one audit row like a tool call; a test proves an out-of-scope call never reaches HA
- [x] #2 Writes are dry runs unless --live; a shadow agent stays in shadow with --live; a test covers both
- [x] #3 hagent --help lists every subcommand, and each subcommand has --help with arguments, defaults and an example; a test checks that every executor tool exposed has a help entry
- [x] #4 hagent invoke covers what code.test_invoke does (synthetic and recorded invocations, dry-run writes, result check), and python.run and code.test_invoke are removed from the turn tools
- [x] #5 The hagent-cli skill loads for every code agent read-only and the agent cannot change it; a private skill of the same name wins
- [x] #6 The turn preamble points to the skill instead of describing python.run and code.test_invoke
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Lead design (2026-12-01): a per-run Unix socket, not the worker pipe pair.
1. App: code/cli_channel.py. For each run_command the app opens a new Unix socket in a new scratch folder and binds it into the sandbox at /run/hagent.sock (new small tmpfs at /run, read-only after the bind). Each process connects on its own. The app takes agent, turn and mode from the socket, never from the frame. The frame is call + seq + tool + args + live. The socket goes away when the command ends. The network block stays: the harness seccomp filter allows only AF_UNIX, and the sandbox has its own net namespace.
2. Handler: one CodeCalls per command (limits worker.tool_calls and worker.model_calls), origin code, so every call is audited and approval_required fails at once. Without live: shadow + record_own (dry run, as python.run). With live: the turn mode; a shadow agent stays shadow (shadow_now, fail closed). Executor = for_code plus the CLI turn tools logs.invocations, logs.read, logs.errors, code.test_invoke. MemoryShadow recorder. Calls run one at a time.
3. Launcher/sandbox/test runner: thread a socket bind through launcher.run, Sandbox.run_scratch and TestRunner; HAGENT_SOCKET in the env; a hagent wrapper in /tmp/hagent-bin.
4. Client: hagent/_socket.py (frames over the socket), _call.py falls back to it when _hagent_channel is not loaded; HAGENT_LIVE=1 opts in to real writes. hagent/__main__.py + hagent/cli.py: argparse subcommands for every exposed tool (ha, knowledge, llm, output, peer, logs, invoke), --help with arguments, defaults, live rule and example, --json, --live on write commands. The generator (code/library.py) writes _commands.py with the tool specs. New wheel hash in the template lock.
5. Turn tools: remove python.run; code.test_invoke leaves the turn tools and stays an executor tool for the CLI only.
6. Skill hagent-cli shipped in the app, loaded read-only for each code agent with a second Skills source after the private one (private name wins, keep_first).
7. Preamble: a short pointer to the skill and the CLI in place of python.run/code.test_invoke text.
8. Tests: real-sandbox tests for CLI and library over the socket (out-of-scope never reaches HA, dry run default, live, shadow stays shadow, audit row per call), help coverage test, skill precedence test.
9. Docs: design-code-first 9.5, 10.1/10.2, 11.4, 15 (record the socket choice); api.md and frontend help if they name python.run; CHANGELOG.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented in commit f28687e (branch task-84). mise run check passes.

Channel: the lead's bound socket (/run/hagent.sock) cannot work. The harness seccomp filter refuses connect() on Unix sockets too (EPERM, checked in a real sandbox run). Built instead: the app makes a SOCK_SEQPACKET socket pair for each command and passes one end into the sandbox (pass_fds, HAGENT_CHANNEL_FD). Each process makes its own SOCK_STREAM socket pair and sends one end over the control socket (SCM_RIGHTS). The app takes the agent, the turn and the mode from the control socket, never from the frame. The network block stays. The seccomp filter is unchanged. Override option for the lead: allow connect for test runs, then a bound socket works. Design doc section 10.4 records the choice.

Rules: writes are dry runs unless --live or HAGENT_LIVE=1. A shadow agent stays shadow. The audit request records "live". No schema change (tool_audit.origin stays 'code').

CLI: hagent has a subcommand for each code tool, the logs tools and invoke. Each --help gives the arguments, the defaults, the live rule and an example. A test checks that each exposed tool has a subcommand.

Turn tools: python.run and code.test_invoke left the model tools. hagent invoke covers code.test_invoke. The client library replaces python.run.

Skills: hagent-cli and model-calls ship read-only from the app. A private skill of the same name wins (keep_first). Tests check both skills for each code agent. The preamble points to them.

Limits: nested hagent invoke shares the process limit of the test UID. Old environments have no hagent program until the operator approves the new lock. A subprocess started from Python needs pass_fds to keep the channel (the skill says so).

Review fixes (review84: S1, S2, S3, N1, N2, N3). Merged impl2 (TASK-67, 77, 78, 81, 85). The CHANGELOG keeps one Unreleased section.

S1: a control message without exactly one descriptor is a bad message. The app skips it. A read of 0 bytes is the end of the stream only when poll reports a hang-up. The app holds the run end of the control socket until the command ends, so an empty message also reads as 0 bytes. The review's wording ('a zero-byte read is the end') would keep the empty-message hang.

S2: TestRunner.command puts the stdout and the stderr of a command with a channel in hagent_data frames (frame_streams). Each frame keeps the end of its stream. Both frames fit in 6,300 characters with the notes. So the 7,000-character limit of run_command never cuts the start of a frame. The notes of the app stay outside the frames. The docstring of conversation_tools is corrected.

S3: removed MAX_CONNECTIONS; worker.tool_calls counts the calls. The app serves 8 streams at the same time. Other streams wait in a queue of up to 64, for at most 10 s (WAIT_SECONDS). A stream above the queue or past its wait gets a call_result frame with channel_busy (seq 0). The client tries a busy call again (from 0.05 s to 1 s, at most 30 s in all). The client reads a pending busy frame after EPIPE. Client errors name the cause: EBADF or ENOTSOCK names pass_fds and close_fds=False; EPIPE, ECONNRESET or an early end says that the app closed the stream. The client checks the control descriptor before socketpair. Without that check, a closed descriptor number could be reused by the new pair. The skill states the call cost (about 0.3 s), the 60 s wall time, the library for many calls, and the cap of 8 for long-lived processes. Design 10.4 is updated. The client wheel hash in the template lock is updated.

N2: close() closes waiting streams and streams whose task never started.

Tests: test_code_cli_channel.py has fast unit tests: S1 messages, hostile descriptors with no leak (N1), a 2^31 frame header, queue and serve, busy above the queue, busy after the wait, close, client retry, and client errors. test_code_cli.py has real-sandbox tests: 12 processes that keep their streams, and 300 calls through xargs -P 6. Both fail on the old channel code (4 of 12 failed with Broken pipe) and pass now. A framing test is also added. Not done: N4 (pytest opt-out) and N8 (a test of the skipped-path filter).
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-12-01 01:25
---
Finding (spike, real sandbox): connect() on a Unix socket in the sandbox fails with EPERM. The harness seccomp filter (pydantic_ai_harness bubblewrap _seccomp) denies connect, bind, listen, accept, sendto and get/setsockopt on every socket, Unix sockets included, on purpose. It allows socket/socketpair(AF_UNIX, SOCK_STREAM), sendmsg and recvmsg. So the bound socket at /run/hagent.sock cannot work without loosening the sandbox. Chosen alternative (keeps the filter unchanged): the app passes one end of a SOCK_SEQPACKET socketpair into each run (pass_fds). Each process makes its own socketpair(AF_UNIX, SOCK_STREAM) and sends one end to the app with SCM_RIGHTS (sendmsg). Each process then has its own stream, so frames never mix. Agent, turn and mode still come only from the control socket, never from the frame. Override for the lead: allow connect for test runs (a change of the sandbox boundary); I did not make it. Reading of 'run mode caps --live': the agent mode (shadow stays shadow); HAGENT_MODE=test does not cap it. ha services maps to ha.admin_read get_services (admin level only); no new tool added.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2. hagent CLI and import hagent in the sandbox over a per-command channel (control socket fd, one stream per process); writes are dry runs unless --live; python.run and code.test_invoke removed; output framed as hagent_data. Chains, pipes, xargs bursts and 300-call loops tested in a real sandbox.
<!-- SECTION:FINAL_SUMMARY:END -->
