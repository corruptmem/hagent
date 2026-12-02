- Code agents: the transcript keeps the steps that a compaction removes
  during a turn (TASK-116). A provider compaction replaces the older
  messages of the history with one compaction part, so the snapshot of
  the turn lost its start. A delegation (`delegate_task`, `run_workflow`)
  in that start was hidden, but the turn still listed the helper calls
  (`code_sub_agent`). The new capability `CompactionSteps` appends the
  summarized messages of the turn to the steps file of its run
  (`.hagent/history/<run ID>/compacted-steps.jsonl`). The summary tier of
  `TieredCompaction` (`StepsSummarizingCompaction`) also appends them. On
  that path, a tool result that `ClearToolResults` cleared stays cleared. The transcript shows
  them before the compaction marker, with the task and the answer of each
  delegation. `start_lost` is now false when the steps hold the prompt.
  Turns before this change keep their lost start.
