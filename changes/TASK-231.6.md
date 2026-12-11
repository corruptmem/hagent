- Each agent type has its own knowledge stores and its own embedding model
  (TASK-231.6). An agent attaches and searches only the stores of its type.
  The upgrade gives each store a type. It copies a store that pipeline agents
  and code agents both attach: the code agents keep the original, and the
  pipeline agents get the copy. The two stores do not stay equal afterwards.
  Text that has a vector keeps it, also in a copy. Text that waits for a
  vector can get one after the upgrade, for a price.
- The Knowledge page of an agent type selects its embedding model. A change
  shows the cost first and needs a confirmation. The search uses the old model
  until the new index is complete.
- The embedding of a document, of the reference store and of the HA entity
  list counts in the daily budget of the agent type. The separate daily budget
  of the calls of no agent (`no_agent_daily_budget_usd`) and its HA repair
  issue are gone. Your old value has no effect now. The app writes it to the
  log one time. Check the daily budget of each agent type.
- If `no_agent_daily_budget_usd` was 0, the upgrade turns vector search off
  for both agent types, and keeps the vectors. To turn it on, choose the
  embedding model on the Knowledge page of the agent type in the settings.
- Text of an agent with no budget left does not stop a change of the model.
  It gets its vector when the agent has budget again.
- After a failed embedding call, the app waits longer before each new try, up
  to one hour. A change of the settings starts a new try at once.
- A pipeline agent whose store was copied can list its old files as new one
  time, in its first turn after the upgrade.
- The upgrade does not change text. If a note, a skill or a schedule
  instruction of a pipeline agent names the ID of a copied store, put the new
  ID there. The address of the store page ends with it.
- Machine agents have no knowledge stores. The upgrade removes their
  attachments, which no part of the app used.
- API: the stores have `agent_kind`, and a new store needs it. The embedding
  model is at `api/knowledge/settings/{kind}`. `api/knowledge/status` and a
  search with no store need `kind`.
