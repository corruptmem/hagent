---
id: TASK-215
title: Redact secret values in tool results before the model sees them
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-09 04:04'
updated_date: '2026-12-09 12:37'
labels:
  - security
  - code-agents
dependencies:
  - TASK-176
priority: low
ordinal: 275000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From TASK-176 open question 1 (lead decision 2026-12-09): a secret that crosses the 8,000-character cut that the model gets leaves a fragment in the snapshot, because only full forms are replaced. Redact tool results (the same secret set: link secret, HA token, API keys) before ToolOutputLimits, so the model, the spill store and the brain files never hold a secret or a fragment. Check the effect on the prompt cache (a stable replacement keeps the prefix stable).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A secret in a tool result never reaches the model, the spill store or a brain file, also across the cut (test)
- [x] #2 The prompt cache prefix stays stable across turns (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Redact each tool result in HagentOutputLimits.after_tool_execute before the bands (cut, spill) act: str via SecretRedactor.text, ToolReturn (value and text content, keep metadata), other values via SecretRedactor.value. Also nested run_code calls.
2. Pass ConversationParts.secrets to output_limits in the turn and to the helper agent (CapabilityParts.secrets).
3. Tests: a secret across the 8,000 cut and across the spill preview never reaches the model; the spill files and a spill read hold no form; ToolReturn; key rotation; helper agent; a rig test over two turns: the tool result text is the same in turn 2 and the turn 1 parts are a prefix of the turn 2 request; no brain file leak. Update the TASK-176 test (the model no longer gets the rotated key).
4. design-code-first rule, changelog fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented (batch 6): HagentOutputLimits.secrets and redact(); output_limits(secrets=...); CapabilityParts.secrets for the helper agent; the turn passes ConversationParts.secrets. The capabilities run after_tool_execute in reverse order, so the work log and the step persistence (earlier in the list) get the redacted result.
Tests: new app/tests/test_code_result_redaction.py (7 tests, incl. a control run that shows the fragment leak without redaction); test_code_redaction updated. Related suites: 339 passed (test_code_result_redaction, test_code_redaction, test_code_spill, test_code_capabilities, test_code_conversation, test_retry_layers, test_sub_agent_models, test_import_cycles, test_pydantic_ai_private, test_code_snapshot_loss, test_harness_reach, test_code_work_log). ruff and mypy clean.
Not in scope: the pipeline harness tool results (pipeline/turns/tool_results.py) get no such redaction; the task names code agents only.

Review gap fixed (batch 6): a ModelRetry or ToolFailed message of a tool also went to the model unredacted (probe showed the leak). HagentOutputLimits.wrap_tool_execute now redacts the content of ToolRetryError and ToolFailedError and raises new errors with no cause. Test: test_a_secret_in_a_tool_error_never_reaches_the_model[retry|failed]. Related suites: 294 passed.

Review fixes (branch batch6-fix): should-fix 215-0: SecretRedactor.value converts a value that json cannot write (Pydantic model, dataclass, set, or a container that holds one) with to_jsonable_python, and an object with no JSON form becomes its text; the redacted data replaces it only when it holds a form. Nit 215-1: HagentOutputLimits.wrap_tool_execute also redacts a SkipToolExecution result (guard refusal) and a raw ModelRetry or ToolFailed from another hook. Nit 215-2: the fragment names the retry and failure messages, guard refusals and non-JSON results. Nit 215-3: design-code-first states the rule that an agent must not write back a value that holds [redacted]; a test pins that a nested run_code call gets the full redacted result. Tests in test_code_result_redaction.py; each new test fails without the fix.

215-0 detail: the conversion runs per leaf in redact(); media (BinaryContent, FileUrl) stay as they are, also next to a text with a secret.
<!-- SECTION:NOTES:END -->
