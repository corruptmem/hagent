- The model catalogue (`GET api/models/catalogue`), `self.list_models` and
  `llm.list_models` take an optional `sort` argument. `price` sorts by the
  input rate plus the output rate, lowest first, with no price last. `tier`
  sorts by the operator tier: light, standard, heavy, then no tier. Ties
  keep the catalogue order. Without `sort`, the order does not change
  (TASK-226).
