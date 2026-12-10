- The default agent of a machine posts the text that ends a turn, also when
  a request decision, a trigger or a wake started the turn. Before, this
  text went nowhere. When the agent has nothing to tell, it ends the turn
  with the tool `end_silently` and posts nothing. It does not repeat a text
  that `post_message` posted in the same turn.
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
- A machine that exists needs the new agent: build the image and run
  `deploy/machine/update-agent.sh`.
