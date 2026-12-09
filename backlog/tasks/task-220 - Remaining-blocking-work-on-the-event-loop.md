---
id: TASK-220
title: Remaining blocking work on the event loop
status: To Do
assignee: []
created_date: '2026-12-09 08:54'
updated_date: '2026-12-09 09:15'
labels:
  - performance
  - app
dependencies:
  - TASK-188
priority: medium
ordinal: 282000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From TASK-188 (report: other blocking calls). File I/O on the loop: repos/accepted.py store_record/read_record (per guard check, accept or repo sync; fix with asyncio.to_thread plus a lock per record file), the rmtree of the skill import clone (TemporaryDirectory exit). CPU on the loop: pydantic_ai_harness FileStepStore.save_snapshot dumps the whole history at each model cycle; latest_snapshot validates the whole history at each turn start (code/conversation.py _newest_complete, _expiry_of); ConversationSearch parses all kept snapshots; the pipeline turn finish dumps the messages. TASK-200 (delta log) may remove the snapshot cost.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 No file I/O of the guard and skill paths runs on the loop (test with a slow file system fake)
- [ ] #2 The loop lag of a code turn with a large history stays under 0.2 s (measured), or the remaining cost is recorded with TASK-200
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Also: outputs.component imports code.declarations (the output overview); the pipeline and machine harnesses reach the code package through it (recorded edges in tests/test_harness_reach.py). Move the declarations read behind the harness interface.
<!-- SECTION:NOTES:END -->
