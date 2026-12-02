---
id: TASK-110
title: Record how much a failed provider call streamed
status: To Do
assignee: []
created_date: '2026-12-02 01:16'
labels: []
dependencies: []
priority: medium
type: feature
ordinal: 153000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-101 shows a failed or timed-out provider call with its duration and recorded output tokens, but a streamed call that fails without a usage event records no output, so the trace cannot tell a hung request from a runaway stream (two live 900 s ModelRequestTimeouts on 2026-12-01/02). Record, for each streamed call, the bytes and parts received, the time of the last chunk, and an estimate of output tokens, also when it fails; show them in the trace.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A failed streamed call stores received bytes, part counts by kind, the time of the last chunk and an estimated output token count
- [ ] #2 The trace panel shows them for a failed call (for example: ran 15 min, last chunk 2 s before the end, about 40k tokens streamed)
- [ ] #3 A non-streamed call (native compaction) is marked as such, so a hang there is visible
- [ ] #4 Tests with a fake stream that fails mid-way and one that hangs
<!-- AC:END -->
