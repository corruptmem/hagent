- The default agent of a machine goes on with its waiting items in less than a
  minute after the operator raises the budget of all machine agents. `GET /self`
  has the new field `budget.spent`. A machine that exists needs the new agent:
  `deploy/machine/README.md`, section 9 (TASK-238).
