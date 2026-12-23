- A text that does not fit the rest of a budget no longer stops the agents of
  its type. Before, the app tried the embedding of the text again each minute
  and held the budget each time, so the check that frees the budget never ran.
  The queue also continues with the texts of other agents that still fit.
- The confirmation of a change of the embedding model, or of the agent type of
  a store, is for the amount that you saw. When the cost went up while the
  dialog was open, the app asks again and shows the new amount.
- API: `confirm_estimate` with the `texts` and the `cost_usd` of the estimate
  takes the place of `confirm: true`. Only `confirm: true` now fails with 400
  `confirm_estimate_required` when the change needs new vectors.
