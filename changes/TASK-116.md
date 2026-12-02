- Code agents: the transcript keeps the steps that a compaction removes
  during a turn (TASK-116). A provider compaction replaces the older
  messages of the history with one compaction part, so the snapshot of
  the turn lost its start. A delegation (`delegate_task`, `run_workflow`)
  in that start was hidden, but the turn still listed the helper calls
  (`code_sub_agent`). The new capability `CompactionSteps` stores the
  summarized messages of the turn as the repository event
  `compaction_steps`. The transcript shows them before the compaction
  marker, with the task and the answer of each delegation, and the turn
  no longer shows `start_lost` when the prompt is back.
