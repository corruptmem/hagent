- The chat of a code agent numbers the turns within the agent: 1, 2, 3
  (TASK-119). The turn ID comes from one counter for all code agents, so it
  had gaps (285, 292, 294). The chat, the turn view and the goal panel show
  the per-agent number. The links, the traces, the run IDs and the commit
  messages keep the turn ID. A migration numbers the earlier turns. The
  conversation routes give `number` for each turn, and the goal route gives
  `turn_numbers`.
