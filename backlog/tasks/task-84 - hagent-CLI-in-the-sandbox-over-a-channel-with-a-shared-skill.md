---
id: TASK-84
title: 'hagent CLI in the sandbox over a channel, with a shared skill'
status: To Do
assignee: []
created_date: '2026-12-01 00:47'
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
- [ ] #1 run_command processes get a channel; every CLI request goes through the tool executor and writes one audit row like a tool call; a test proves an out-of-scope call never reaches HA
- [ ] #2 Writes are dry runs unless --live; a shadow agent stays in shadow with --live; a test covers both
- [ ] #3 hagent --help lists every subcommand, and each subcommand has --help with arguments, defaults and an example; a test checks that every executor tool exposed has a help entry
- [ ] #4 hagent invoke covers what code.test_invoke does (synthetic and recorded invocations, dry-run writes, result check), and python.run and code.test_invoke are removed from the turn tools
- [ ] #5 The hagent-cli skill loads for every code agent read-only and the agent cannot change it; a private skill of the same name wins
- [ ] #6 The turn preamble points to the skill instead of describing python.run and code.test_invoke
<!-- AC:END -->
