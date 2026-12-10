- The default agent of a machine posts the text that ends a turn, also when
  a request decision, a trigger or a wake started the turn. Before, this
  text went nowhere. When the agent has nothing to tell, it ends the turn
  with the tool `end_silently` and posts nothing.
- A change of the definition wakes a machine agent only when the machine
  reads a changed field. The field `instructions` has no meaning for a
  machine agent.
- curl calls in the shell of the default agent count under their turn, for
  example the Home Assistant reads.
- `GET api/agents/{id}/chat/timeline` gives the cost and the new field
  `model_calls` of a machine turn.
- A machine that exists needs the new agent: build the image and run
  `deploy/machine/update-agent.sh`.
