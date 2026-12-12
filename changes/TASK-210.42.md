- The card of a decided HA access request of a machine agent has an Undo
  button. An undo of a grant makes a new definition version that takes back
  only the parts that are still from the grant. A part that changed later,
  or that a later grant holds, stays, and the card says why. An undo never
  gives the agent more access than it has now. An undo of a denial opens the
  request again before it expires. After the expiry, an undo of a grant
  still takes the scope back and marks the request `revoked`. Only the
  management API can undo a decision (TASK-210.42).
- Rollback: a release before this one shows a `revoked` request with no
  state word on its card, and the agent sees a state that its client does
  not know. The data stays.
