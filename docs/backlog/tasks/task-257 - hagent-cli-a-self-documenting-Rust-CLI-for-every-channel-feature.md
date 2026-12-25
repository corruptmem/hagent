---
id: TASK-257
title: 'hagent-cli: a self-documenting Rust CLI for every channel feature'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-19 00:22'
updated_date: '2026-12-25 21:07'
labels:
  - machine
  - cli
dependencies:
  - TASK-256
priority: high
type: feature
ordinal: 386000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator wants one command-line program in each machine that gives a machine agent every feature of the machine channel (design-machine section 5), and documents itself. Build it in Rust as hagent-cli. The app writes it to /hagent/bin/hagent-cli (TASK-256), so each machine gets the version that matches its channel with each app upgrade.

Scope (operator decision 2026-12-19):
- A typed subcommand for each hagent route: self and scope, inbox (read with long poll, ack, lease, result), messages (post, draft and extend, pin), pins, harness requests, outputs and devices, ports, repositories, versions and backup, agents, radio.
- Typed subcommands for the common native operations: HA state, states, history, logbook, statistics, services and a service call; an LLM ask with a model; A2A send to a peer; the list of models.
- A raw passthrough for each other route: hagent-cli api METHOD PATH with an optional JSON body, for full LLM payloads, OTLP and the HA WebSocket subset.

The CLI talks to the channel on the socket /hagent/ipc/hagent.sock (HAGENT_SOCKET), else on HAGENT_URL. It adds no policy: the channel checks each call.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 hagent-cli is one self-contained, statically linked x86_64 binary (musl): file shows "statically linked", ldd shows "not a dynamic executable", and it runs in a machine with no extra package
- [x] #2 hagent-cli help lists every command with one line; hagent-cli help <command> (and <command> --help) gives the arguments, the channel route, the error codes and an example
- [x] #3 Each route of the channel route list (machine/channel_index.py TEXTS) is reachable through a typed command or the documented api passthrough; a test fails when a channel route has no command
- [x] #4 Output is readable text by default and the exact JSON of the channel with --json; a channel refusal prints its code and reason and gives a non-zero exit status
- [x] #5 mise run check runs cargo fmt --check, cargo clippy with warnings as errors and cargo test; the tests use a fake channel, not a live app
- [x] #6 The app build compiles the binary with a pinned Rust toolchain, and the app writes it to /hagent/bin/hagent-cli with an atomic rename
- [x] #7 The default agent instructions, /hagent/run/AGENTS.md and design-machine.md name hagent-cli help as the entry point
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator 2026-12-23: build it as components/hagent-cli, and put it into every machine as /hagent/bin/hagent-cli. The default agent is now in hagent-default-template, so its part of AC 7 is a change of that repository.

Built on branch hagent-cli (8cffbe05), merged into main 2026-12-23, not deployed. Lead review: app part, transport and command code read, help and errors tried. Full check green: app 4489, cli 47 and 12, integration 155 and 21, machine-agent 377, agent programs 58, web 767. The check found one bug: a signal during a quiet inbox read gave exit 3 in place of 130 under load (5376 of 28887 runs before the fix, 0 of 30316 after). Open: AC 7 needs the change of hagent-default-template (text ready, publish it with the release that has the program); a run in a real machine; the PATH link needs a new machine image.

2026-12-23, operator decision: the default template has one way to reach hagent, hagent-cli. hagent_machine is gone from hagent-default-template (commit c84adebc); the agent keeps a private client in hagent_agent/channel.py. Open: hagent-cli cannot start a turn of its own, so calls of a service or a timer show as counts for each hour. hagent_machine.new_turn did that. The UI text in OutsideHour.tsx still names it.

2026-12-25 backlog review at 6339f742. All criteria were checked. Read-only check of the live system: hagent-cli help runs from /hagent/bin in both machines. test_hagent_cli_routes.py passes. The PATH link still needs a new machine image; no criterion asks for it.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The app puts hagent-cli into each machine, with a command for each channel route. The route test, the checks of the crate and a run in two live machines prove the criteria.
<!-- SECTION:FINAL_SUMMARY:END -->
