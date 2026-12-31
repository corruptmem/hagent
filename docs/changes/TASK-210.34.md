- The default agent of a machine answers a decision on its request: it does
  the work that needed the access and gives the result. Before, this text
  went nowhere.
- The default agent can tell the operator the result of a turn that a trigger
  or a wake started. Such a turn ends with the tool `tell_operator`, which posts
  one message, or with the tool `end_silently`, which posts nothing. The
  tool `post_message` is not there in such a turn, so the agent cannot
  repeat a message in other words.
- An answer of the default agent does not repeat a text that `post_message`
  posted in the same turn.
- A message of a machine agent has `notice: "no_target"` when the setting
  `pin_notify` names no user and no service. Before, it had `sent`, although
  no notice went out.
- After a change of the brief, the default agent sees the old and the new
  brief, so it can change what does not fit.
- A change of the definition wakes a machine agent only when the machine
  can see a changed field. The field `instructions` has no meaning for a
  machine agent. One wake names the fields of each edit since the last
  one, also after a restart of the app.
- An approved harness request puts only the item `request_decision` into the
  inbox, and no `definition_changed` wake. So it starts one turn, not two.
- curl calls in the shell of the default agent count under their turn, for
  example the Home Assistant reads. A machine with curl settings of its own
  keeps them, and its curl calls count outside the turn.
- `GET api/agents/{id}/chat/timeline` gives the cost and the new field
  `model_calls` of a machine turn.
- A machine that exists needs the new agent: see "Update an agent that exists" in
  `components/default-template/README.md`.
