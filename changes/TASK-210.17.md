- A machine agent can ask for more Home Assistant access. It sends a
  **harness request** with a reason on its channel. The chat shows the
  request with Approve and Deny, and the operator can approve only some
  parts. The card shows what an approval changes, for example the entities
  that become controllable. The app refuses a partial approval that would
  open a part that the operator did not allow. An approval makes a new
  definition version with a note, and the agent gets the decision in its
  inbox. The agent can never approve its own request (TASK-210.17).
