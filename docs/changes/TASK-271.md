- Machine agents make their own input entities in HA: a button, a select, a
  number, a text or a switch (TASK-271). The agent uses the new channel routes
  `/inputs` or the commands `hagent-cli input`. The entity is on the device of
  the agent or on one of its managed devices. Each change in HA becomes an
  inbox item with the value and the HA user. HA shows an error when the agent is
  off or its inbox does not take the change.
- Any HA user who can use an input entity can change it, also a user who is not
  an administrator. An input gives the agent no right in HA.
- `guardrails.max_outputs` now counts the outputs and the inputs together.
  `guardrails.max_output_changes` also bounds the changes of the inputs, with
  counts of their own.
- The /outputs panel shows the inputs with their values. New management route:
  `DELETE api/agents/{id}/inputs/{key}`.
- Link revision 20: an input can name a managed device, and the command `input`
  has the name of the user. Update the integration and restart HA to get both. An
  older integration shows the inputs on the agent device and sends no name.
- hagent-cli sends a whole number as a whole number, also for an option that
  takes a decimal number.
