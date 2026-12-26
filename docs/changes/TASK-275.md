- Machine agents make lights in HA (TASK-275): the input `light`. It has each color mode
  of HA, the brightness, the colour temperature, effects, transitions and flashes. The
  agent gets each change in its inbox. It writes back what the lamp really does.
- A light that goes on again gets its last brightness, colour and effect.
- The inbox item of a light has the new field `action` for a transition or a flash.
- There is no light output, because HA has no light without a control.
- The outputs panel shows a light with its brightness, its colour or colour temperature,
  and its effect.
- Link revision 22. Update the integration and restart HA to get lights. An older
  integration keeps its other entities, and the agent gets the warning
  `integration_too_old`.
