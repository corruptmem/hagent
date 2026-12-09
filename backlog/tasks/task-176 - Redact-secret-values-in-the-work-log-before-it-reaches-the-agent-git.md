---
id: TASK-176
title: Redact secret values in the work log before it reaches the agent git
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-06 03:28'
updated_date: '2026-12-09 03:47'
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
- [ ] #1 BrainWorkLogStore.append replaces the secret values that the transcript redaction knows before it writes an entry; the snapshot and steps files get the same treatment.
- [ ] #2 A test proves a secret in a large tool result never reaches the work log file or a brain commit.
- [ ] #3 docs/design-code-first.md records the rule.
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
