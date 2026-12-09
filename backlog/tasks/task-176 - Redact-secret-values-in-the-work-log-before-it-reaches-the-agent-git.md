---
id: TASK-176
title: Redact secret values in the work log before it reaches the agent git
status: Done
assignee:
  - '@claude'
created_date: '2026-12-06 03:28'
updated_date: '2026-12-09 05:23'
labels:
  - security
  - code-agents
dependencies: []
priority: medium
ordinal: 219000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Follow-up of TASK-167. The work log keeps up to 256 Ki characters of each tool result in .hagent/history/<run>/work-log.jsonl, which the brain git commits. The snapshot path never redacted secrets either, but it held only the 8,000-character cut, so a secret later in a large result (for example a config dump) now reaches git.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 BrainWorkLogStore.append replaces the secret values that the transcript redaction knows before it writes an entry; the snapshot and steps files get the same treatment.
- [x] #2 A test proves a secret in a large tool result never reaches the work log file or a brain commit.
- [x] #3 docs/design-code-first.md records the rule.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Move secret_forms/redact/REDACTED/MIN_SECRET_CHARS from code/transcript.py to a shared module code/redaction.py with a SecretRedactor (late-bound secrets callable, forms cached by secret tuple, fast-path scan).
2. Redact before each write in the brain history: LockedFileStepStore (run.json metadata, events error/metadata, tool_effects effect_summary, snapshot messages), BrainWorkLogStore.append (whole record, before the 256 Ki cut), CompactionSteps.save (parsed messages, then dump).
3. Wire: ConversationParts.secrets, component passes lambda: self.secrets() (the inspect secrets: link secret, HA token, API keys).
4. Tests: large result with secret at ~100k chars, JSON-escaped secret in args, split stream deltas, key rotation; scan work log, snapshot, steps, events and git objects.
5. Measure the cost on a 256 KiB result and a multi-MB snapshot.
6. Rewrite the rule in docs/design-code-first.md and module docstrings; changes/TASK-176.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on branch worklog-redact (commit 5df68eac). Shared code/redaction.py (moved secret_forms/redact from transcript; added the double-escaped form and SecretRedactor with a fast path). Redaction before write in LockedFileStepStore (snapshot messages, event error/metadata, tool effect summary, run metadata), BrainWorkLogStore (whole record before the 256 Ki cut; chars = redacted length), CompactionSteps (parsed messages), chat.jsonl. Secrets: ConversationParts.secrets = CodeComponent.secrets (link secret, HA token, API keys), read at each write (key rotation). Tests: app/tests/test_code_redaction.py (8 tests, incl. git object scan). Cost: 256 KiB result about 1.5 ms; 4 MiB snapshot about 22 ms per save, in the worker thread. Open: secret across the 8,000-char model cut leaves a fragment in the snapshot; agent-written files not redacted; old commits keep secrets; no agent-declared secret mechanism exists.

Fix round after review: the redactor probes the JSON text for the JSON escape of each form, so a secret escaped twice inside a string is found (S1). A component test checks the runner parts against CodeComponent.secrets bound after the build (S2). Dict keys are redacted (N1). The redactor cache is one tuple (N2). The runner and CompactionSteps keep one redactor each (N3). The docstring names inspect_secrets (N4). The design doc records the limits: event loop cost, forms not covered, prompt cache miss (N5 to N7).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
code/redaction.py SecretRedactor replaces the known secret values (link secret, HA token, API keys; raw, JSON escapes and double escape) in every brain file writer: snapshots, events, tool effects, run.json, work log (before the 256 Ki cut), compacted steps and chat.jsonl. Secrets are read at each write (rotation). An end-to-end test scans every file and git object. Limits recorded in design-code-first. Follow-up TASK-215 (redact before the model sees a result). Full check: 5202 passed + the fixed override-count test.
<!-- SECTION:FINAL_SUMMARY:END -->
