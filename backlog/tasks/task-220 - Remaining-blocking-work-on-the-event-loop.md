---
id: TASK-220
title: Remaining blocking work on the event loop
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-09 08:54'
updated_date: '2026-12-09 14:30'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. File I/O: repos/accepted.py gets async read/store wrappers (asyncio.to_thread); store_record takes a lock per record file (fixed pool of threading locks, the temp file name is shared). Snapshot.load/accept/sha, accepted.update, guard_service._settle and definition_writer._accepted await them.
2. Skill import: the TemporaryDirectory is made and cleaned up in a thread (keeps its rmtree and finaliser); the work_dir mkdir moves to the thread too.
3. Slow-file-system fake test: patched file calls fail on the loop thread and sleep in a worker thread; guard and skill paths.
4. CPU: measure the loop lag of save_snapshot, latest_snapshot and list_snapshots (ConversationSearch) for a realistic large history (about 7.7 MB, many small parts). LockedFileStepStore splits the dump and validation into per-message pieces in a worker thread where the result stays byte-identical. Record what stays (the capability deepcopy, the payload json.dumps) with numbers against TASK-200.
5. Declarations: a Harness method required_outputs(conn, agent) (BaseHarness default empty); CodeHarness reads the last valid declarations; the outputs component gets it through app.py. Drop the recorded edges in tests/test_harness_reach.py.
6. Loop-lag test with LoopWatch for a large history; changelog fragment changes/TASK-220.md; design notes.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Also: outputs.component imports code.declarations (the output overview); the pipeline and machine harnesses reach the code package through it (recorded edges in tests/test_harness_reach.py). Move the declarations read behind the harness interface.

2026-12-09 (branch loop-blocking):
- File I/O: repos/accepted.py load_record/save_record run read_record/store_record in a worker thread; store_record holds a lock per record file (64 threading locks by path; all writes share the .tmp file). Snapshot.load/accept/sha (sha is async now), accepted.update, guard_service._settle and definition_writer._accepted use them. skills/fetch.py makes the TemporaryDirectory (with the work_dir mkdir) and cleans it up in a thread; shutil.which also in a thread. Test: test_loop_blocking.py slow file system fake (patched read_text/write_text/replace/chmod/mkdir/mkdtemp/rmtree fail on the loop thread, sleep 20 ms in a worker).
- CPU: LockedFileStepStore overrides save_snapshot, latest_snapshot and list_snapshots: dump and validation in a worker thread, one message at a time (code/message_pieces.py), so the loop gets the GIL between messages. Same file bytes and same messages as the harness store (tested).
- Measured (dev PC, 297 messages, 1185 parts, 8.5 MB, tool results as JSON text): worst loop lag of one save 56-71 ms harness store, 16-25 ms app store; latest_snapshot about 15 ms both; list_snapshots (1 kept snapshot) 28 ms harness, 20 ms app. Object-heavy tool results (7.3 MB): save 206-244 ms harness, 62-194 ms app; latest 238-251 ms harness, 42-110 ms app; list 920 ms harness (3 kept), 45 ms app (1 kept).
- Stays (record for TASK-200): the two deepcopy calls of the messages in the step persistence capability at each save (harness code, on the loop: 9 ms for the string history, 134 ms for the object-heavy history); json.dumps of the whole payload and the parse of the whole file (one C call, in the thread, about 40-50 ms each at 8 MB, holds the GIL); message_hash of each message in ConversationSearch run_history (harness); the pipeline turn finish dump (one turn, small).
- Declarations: Harness.required_outputs(conn, agent) (BaseHarness: {}); CodeHarness reads get_last_valid; app.py sets outputs.harnesses = router.harnesses; the overview calls it in the same DB transaction. The two recorded edges of tests/test_harness_reach.py are gone.

2026-12-09 follow-up:
- Correction: the earlier list figure (920 ms harness, 3 kept, against 45 ms app, 1 kept) does not compare like with like: the harness store in that run kept 3 snapshots of each run. With 1 kept snapshot in each store: 28 ms harness, 20 ms app (8.5 MB string history).
- ConversationSearch over 20 runs of the 8.5 MB history (the snapshot of run n holds n/20 of the history): the harness search held the loop for 300-507 ms, mostly in the BM25 ranking (_render_matches, 300-385 ms in one call; _load_sections 1.6 s across awaits). New ThreadedConversationSearch (code/history.py) runs each search in a worker thread on its own event loop, with the durable operation name 'search'. Same answer; worst loop lag 136 ms.
- The guard flow test (test_code_guard.py) runs a rejected and an accepted change under the slow file system fake (tests/helpers/slow_disk.py): no patched file call on the loop.
- The only harness caller of save_snapshot passes a deepcopy, and the app migration passes freshly loaded messages. So the dump in the worker thread reads messages that no other code changes.
- AC2 was measured on the store operations, the capability deepcopy and the search, not on a full code turn.

2026-12-09 fix round (review of the branch):
- B1: the review proposed anyio.to_thread.run_sync. A gated test showed that it does not wait for the thread on a native Task.cancel() (only on a cancel of an anyio cancel scope). New helper common/threads.py run_to_end: it runs the call in a worker thread and, on a cancel, waits until the thread ends, then raises the CancelledError. A second cancel does not stop the wait. Used by save_snapshot, latest_snapshot, list_snapshots (code/history.py), load_record, save_record (repos/accepted.py) and the clone folder of the skill import (N3). Tests: a cancel during a save (the file is on disk at the cancel; a later save stays the newest), a cancel during a record write, a second cancel.
- Not changed: the harness store methods that the app does not override (append_event, record_tool_effect, register_run, the media-store path) use anyio and abandon their thread on Task.cancel(). That was so before this branch.
- S1: slow_disk patches through monkeypatch.context(). S2: the loop-lag wall-time bound is gone; the test asserts four worker-thread calls (two dumps, two validations). The measured lag stays in these notes.
- N1: ThreadedConversationSearch calls inspect.unwrap(ConversationSearch._search) (pinned in test_pydantic_ai_private.py). N2: the message adapter is built at import. N4: the fake also patches exists, is_dir, is_file, stat, iterdir, glob and open. It found two stats on the loop: guard_service.check and repos/service.py operator_instructions. Both run in a thread now. N5, N6: docstring and design doc fixed; loop lag defined.
<!-- SECTION:NOTES:END -->
