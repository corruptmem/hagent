- Code agents pin chat messages that need a response from the operator
  (TASK-158). The new tools `self.pin`, `self.unpin` and `self.list_pins`
  (in code `hagent.self`, and `hagent self pin`) pin a new post or an
  earlier chat message with a short title. Nothing waits. An agent has at
  most 20 open pins.
- The chat of a code agent shows a pinned bar with the title, the age and
  the reply count of each open pin. A pinned message has Reply, Reply and
  unpin, and Unpin. A reply shows the quoted pin, and the turn prompt
  names the pin and the quote. The agents list shows a badge and a
  "Pinned" list of the open pins of all agents.
- New routes: `GET api/pins`, `GET api/agents/{id}/pins`, and
  `POST api/agents/{id}/pins/{pin_id}/reply` and `.../unpin`. The app
  records the HA user of the Ingress request.
- Each new pin sends one HA notification with the agent name and the pin
  title to the targets of the new setting `pin_notify`. The title is text
  of the agent model. The migration copies the phone approvers into
  `pin_notify` one time.
- Link revision 11: the snapshot of a code agent has `pins`. The
  integration adds the sensor "Open pins" (the count, with the titles as
  an attribute). An older app shows unknown.
- `operator.ask` is removed: a call fails and names `self.pin`. The
  migration turns each pending question of a code agent into a pinned
  chat message.
