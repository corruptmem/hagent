- The default agent of a machine works from its inbox. It answers operator
  messages in the chat with a draft that grows, shows a step for each shell
  command, and gives each invocation its result. It reads the brief and the
  skills in `/hagent`, and it sends traces. The AG-UI server of the image is
  gone. This needs image version 2.
- **Update each machine that exists in the same step as the app.** A machine
  keeps its old default agent, and the old agent does not read the inbox. It
  gives no answer and shows no error. `deploy/machine/update-agent.sh` puts
  the new agent into a machine. Back up the app database and save a version
  of the machine first. The chat history of the agent is empty after the
  update. A revert to an older version brings the old agent back, so save a
  new version directly after the update. `deploy/machine/README.md`, section
  9, gives the steps.
- The default agent gives each answer one time, also after a lost response, a
  long outage of the app or a full disk. With a spent budget or no callable
  model, triggers, wakes and decisions wait for the next budget day or a
  change of the operator.
- The machine image holds the Python library `hagent_machine`. Code in the
  machine uses it to post messages, ask questions, read the inbox and request
  Home Assistant access.
- `GET /self` of the machine channel lists the routes that exist, in `routes`.
- A long poll of a machine inbox ends when its reader is gone or the app
  stops. Before this change, the poll of a stopped agent could take the next
  item, and a stop of the app could wait up to 60 s.
