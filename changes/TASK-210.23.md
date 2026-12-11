- The `/brief` panel of a machine agent keeps text that is not saved through a
  live update and a closed panel. It asks before a save replaces a brief that
  changed in another tab (TASK-210.23).
- The `/budget` panel of a machine agent shows the spend of the last 7 days, the
  sources of the spend of today, and the daily budget with Save and Revert. A
  budget below the spend of today stops new model calls, and the panel says so
  (TASK-210.23).
- The new route `GET api/agents/{id}/usage/week` gives the spend of an agent by
  budget day and by source (TASK-210.23).
- For an agent with sub-agents, the `/budget` panel and the Report tab tell which
  of them counts the sub-agents. The panel also tells when the budget of all
  machine agents stops the agent (TASK-210.23).
- A change of the budget of a machine agent alone makes no version of the
  machine and does not wake the agent. An agent that waits for its budget goes
  on with the new value (TASK-210.23).
