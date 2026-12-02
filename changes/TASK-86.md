- Requests to the operator no longer block the agent (TASK-86). A call
  of a code turn that needs approval files the request and returns
  `approval_pending` at once; the decision arrives later as a
  `request_decision` wake reason. The new tool `operator.ask` asks the
  operator a question (free text, or 2 to 6 options with an optional
  text). The handler code files a held call with `operator.request_call`
  and gets the decision as an invocation of the new kind `operator`.
  Requests survive the turn end and an app restart, and the same open
  request is never filed twice. After an accept, the app runs the stored
  call one time through the normal checks. A shadow agent asks questions
  for real, but files no held call. An agent can have at most 50 open
  requests.
- The goal tool `report_blocked` is gone. An open request to the operator
  ends a goal turn, so the agent does not ask again in each turn. The
  stall pause also asks the operator one question. An answer to it, or a
  Decline of it, resumes the goal.
- The Requests tab of an agent starts with "Waiting for you": one-tap
  answers to questions, and Accept or Reject for held calls. The agents
  list marks each agent with waiting requests. `POST
  api/approvals/{id}/answer` takes `{"decision": "answer", "selected",
  "text"}` for a question.
