- The `/brief` panel of a machine agent keeps text that is not saved through a
  live update and a closed panel. It asks before a save replaces a brief that
  changed in another tab (TASK-210.23).
- The `/budget` panel of a machine agent shows the spend of the last 7 days, the
  sources of the spend of today, and the daily budget with Save and Revert. A
  budget below the spend of today stops new model calls, and the panel says so
  (TASK-210.23).
- The new route `GET api/agents/{id}/usage/week` gives the spend of an agent by
  budget day and by source (TASK-210.23).
