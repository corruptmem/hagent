- A chat message that a spent daily budget blocks now names the budget.
  The status reads "Waiting for more agent budget" or "Waiting for more
  harness budget" instead of "Waiting for a turn". The harness budget
  wins when both are spent. The status shows the amount that the
  next call needs, the spent amount and the limit, and a link to the
  budget setting: the agent definition, or the Settings tab of the
  harness. When the budget is free again, the normal status comes
  back. The chat timeline (`code_turn.budget`) and the conversation
  (`pending_chat[].budget`) carry the budget.
