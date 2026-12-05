# Ask the operator without blocking the agent

> TASK-159 replaced the held calls and the operator requests of this record: [Remove approvals, change requests and the guard judge](2026-12-05-remove-approvals-change-requests-and-the-guard-judge.md).

## Context and Problem Statement

A code agent sometimes needs the operator. A tool call can need approval.
The agent can need a decision or a fact that only the operator has.

Before TASK-86, each of these blocked the agent:

- A held call of a turn waited up to 300 seconds for an answer. The turn
  could do nothing else while it waited. An app restart expired the
  request.
- A call from the handler code that needed approval failed at once with
  `approval_required`. The code could not ask.
- The goal tool `report_blocked` paused the whole goal at once. The agent
  then repeated the blocker in the final text of each later turn.

The operator reads the requests on a phone, often hours later. The agent
must go on with the other work while a request waits.

### Terms

| Term | Meaning |
|---|---|
| Operator request | A question or a held tool call that waits for the operator. The app keeps it as an approval request in the mode `async`. Nothing waits for its answer. |
| Decision | The answer to an operator request: accept, reject or an answer to a question. |
| Delivery | The step that gives a decision to the agent: a wake reason of a turn, or an invocation of the handler code. |

## Decision

Make each request to the operator asynchronous, and deliver the decision
later.

- **No wait.** A call of a turn that needs approval files a request and
  returns `approval_pending` at once. The handler code files a held call
  with `operator.request_call`. `operator.ask` files a question: free
  text, or 2 to 6 options with an optional text.
- **Delivery.** A decision of a turn request becomes a
  `request_decision` wake reason. The wake service puts it into a running
  turn before the next model request, or the reason starts the next turn.
  A decision of a handler request starts an invocation of the kind
  `operator`.
- **Durable.** The request is a database row. It survives the turn end
  and an app restart. A key per agent stops a second copy of an open
  request. The same transaction that queues the wake reason marks the row
  delivered, so the agent gets the decision one time.
- **Same checks.** After an accept, the app runs the stored call one time
  through the tool executor. The scope check, the approval rules, shadow
  mode and the audit log apply as for each other call. A request of the
  handler code runs as a call from code, with its audit row.
- **Shadow mode.** A shadow agent asks questions for real. A question
  changes nothing in HA. A call of a shadow agent that needs approval
  files no request. It fails with `approval_required`, as before.
- **Runaway limit.** An agent can have at most 50 open requests. A new
  request past the limit fails with `request_limit` and sends no
  notification.
- **Goal.** `report_blocked` goes. An open request is a turn-end state of
  the goal verifier, so the agent does not ask again in each turn. The
  stall pause stays. It also files one question of the app to the
  operator. An answer to this question, or a Decline of it, resumes the
  goal. A decision of another question does not. An expiry is no
  decision and does not resume the goal.
- **UI.** The Requests tab of an agent starts with the requests that wait
  for the operator. The operator answers with one tap and an optional
  short text. The agents list marks each agent with waiting requests.

Tradeoffs:

- The model does not get the result of a held call in the same tool
  call. It gets it later as a wake reason, and it must connect the two by
  the request ID.
- A run after an accept uses the definition of that time, not the
  definition of the request. A scope change between the request and the
  accept applies to the run.
- A notification of a question holds no text of the model, so the
  operator must open the UI to read it.

## Alternatives Considered

- **Pydantic AI `BackgroundTools`.** It runs a tool in the background, but
  it holds the run open until each task ends. It also turns a deferred
  call into failure text. It cannot survive a restart.
- **`HandleDeferredToolCalls` with a resume token.** The run stops and
  resumes in the same process. An app restart loses the state, and the
  turn cannot go on with other work while it waits.
- **Harness `AskUser`.** It needs an answer in the same run, or it defers
  the call. The app reuses only its `QuestionOption` type.
- **Keep the wait and raise the time limit.** The turn still holds, and a
  restart still loses the request.

## More Information

- `docs/design-code-first.md`, section 11.6 "Operator requests".
- `docs/api.md`, "Approvals".
- The research note of TASK-86 in the backlog.
- Follow-up: the harness `ApprovalReviewer` reviews only deferred
  approvals in a run, and its review method is private. A later task can
  use it as a first reviewer before the operator.
- Follow-up: the notification of a question has no option buttons. The
  operator opens the Requests tab to answer.
