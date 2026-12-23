- The default agent of a machine goes on with its waiting items in less than a
  minute after the operator raises the budget of all machine agents. `GET /self`
  has the new field `budget.spent`. A machine that exists needs the new agent:
  `deploy/machine/README.md`, section 9 (TASK-238).
- Work of the default agent that paid for model calls and then met a spent budget
  starts again at most 2 times for a free budget. After that, it waits for a new
  budget day or for a change of its own budget or chat model. The agent tells it
  one time in the chat (TASK-238).
