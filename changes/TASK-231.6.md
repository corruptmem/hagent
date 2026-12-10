- Each agent type has its own knowledge stores and its own embedding model
  (TASK-231.6). An agent attaches and searches only the stores of its type.
  The upgrade gives each store a type. It copies a store that pipeline agents
  and code agents both attach: the code agents keep the original, and the
  pipeline agents get the copy. The two stores do not stay equal afterwards.
  The upgrade makes no new embeddings.
- The Knowledge page of an agent type selects its embedding model. A change
  shows the cost first and needs a confirmation. The search uses the old model
  until the new index is complete.
- The embedding of a document, of the reference store and of the HA entity
  list counts in the daily budget of the agent type. The separate daily budget
  of the calls of no agent (`no_agent_daily_budget_usd`) and its HA repair
  issue are gone.
- Machine agents have no knowledge stores. The upgrade removes their
  attachments, which no part of the app used.
- API: the stores have `agent_kind`, and a new store needs it. The embedding
  model is at `api/knowledge/settings/{kind}`. `api/knowledge/status` and a
  search with no store need `kind`.
