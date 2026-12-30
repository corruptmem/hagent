---
id: TASK-293.4
title: Invocations take a `result_key`; `last_result` answers for each key
status: Done
assignee: []
created_date: '2026-12-30 04:50'
updated_date: '2026-12-30 20:39'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: medium
type: feature
ordinal: 521000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: each person who asks one agent more than one kind of question from HA (two AI Task entities, or `hagent.invoke` from several automations). See D8: today a failed question returns the last good answer to another question.

Today: `router/store.py:209-226` (`last_result`) selects by agent and source. `link/protocol.py:332-381` (`parse_invoke`) has no key field.

Size: small to medium (one column, one link field, documents).

Source: code review of 2026-12-30, feature S4. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An `invoke` and an `ai_task` command can carry `result_key`; the app stores it with the invocation.
- [x] #2 `on_failure.mode = last_result` returns only an `ok` result with the same agent, source and key. With none, the result is the error `no_last_result`.
- [x] #3 An invocation with no key never gets the result of an invocation that has another `result_schema`.
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
An invoke and an ai_task command can carry result_key, and the app stores it with the invocation. The last result answers only for the same agent, source, conversation, key and result schema. With none, the error is no_last_result. Link revision 26. After the update, an AI Task gets no_last_result until its first success. Reviewed by a model of another company. On main in 9194de0c.
<!-- SECTION:FINAL_SUMMARY:END -->
