---
id: TASK-36
title: 'Sandbox tool group: run bash and Python in the isolated sandbox'
status: To Do
assignee: []
created_date: '2026-11-22 03:28'
updated_date: '2026-11-22 03:30'
labels:
  - feature
dependencies:
  - TASK-34
  - TASK-35
priority: high
ordinal: 39000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the sandbox from the runtime that TASK-34 chooses. A new tool group, sandbox, lets an agent run a bash command or a Python script in a network-isolated light container. The agent's workspace (TASK-35) is the only writable folder, mounted at a fixed path, so files that the data tools wrote are there, and files that the code writes stay for later turns and for the workspace tools. The root file system is read-only and holds bash, coreutils, Python, pandas, numpy and scipy. The tool returns the exit code, stdout and stderr (clipped to the tool result limit), the run time and the list of files that changed. Images and other binary outputs stay as files; the tool lists them.

Limits come from the definition, with settings defaults: CPU time, wall time, memory, processes, output size, and runs per turn. The sandbox group is off by default. A run counts as a tool call for the turn limits, is recorded in the trace and the audit log, and can need approval like other tools. The Supervisor privileges that TASK-34 found go into config.yaml with a comment, and the README and DOCS explain them.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 sandbox.run runs a bash command or a Python script in the sandbox and returns exit code, clipped stdout and stderr, run time and changed files
- [ ] #2 Code in the sandbox sees only its own workspace (read-write) and the read-only sandbox root; tests prove it cannot read the app data folder, another agent's workspace, the app environment, or reach any network address
- [ ] #3 CPU time, wall time, memory, process and output limits apply from the definition and settings; a run that passes a limit stops and reports which limit
- [ ] #4 The sandbox group is off by default; a definition without it cannot call sandbox tools (out-of-scope test); runs appear in the trace and audit log and follow the approval settings
- [ ] #5 The app image builds with the sandbox root file system; mise run smoke-app passes and runs one sandbox command in the built image
- [ ] #6 config.yaml, README, DOCS, docs/design.md and docs/api.md describe the sandbox, its privileges and its limits; mise run check passes
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Reference (lead): use the harness BubblewrapSandbox / Shell capabilities around the TASK-35 workspace, with the hardening that TASK-34 finds, unless TASK-34 shows they cannot be made a real boundary.
<!-- SECTION:NOTES:END -->
