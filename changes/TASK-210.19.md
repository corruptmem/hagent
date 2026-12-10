- The default agent of a machine works from its inbox. It answers operator
  messages in the chat with a draft that grows, shows a step for each shell
  command, and gives each invocation its result. It reads the brief and the
  skills in `/hagent`, and it sends traces. The AG-UI server of the image is
  gone. This needs image version 2. A machine that exists keeps its old
  agent.
- The machine image holds the Python library `hagent_machine`. Code in the
  machine uses it to post messages, ask questions, read the inbox and request
  Home Assistant access.
- `GET /self` of the machine channel lists the routes that exist, in `routes`.
- A long poll of a machine inbox ends when its reader is gone or the app
  stops. Before this change, the poll of a stopped agent could take the next
  item, and a stop of the app could wait up to 60 s.
