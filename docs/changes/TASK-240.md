- Machine agents: the default agent acks an inbox item again when the inbox
  gives the item again before the agent drops it (TASK-240). This occurs
  when an ack gets lost. Before, the item stayed leased for one lease of
  120 s and used one more attempt.
