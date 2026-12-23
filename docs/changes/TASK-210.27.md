- The `/trace` panel of a machine agent has a search, a type filter and a day
  filter. The app applies them to all stored turns. The search also finds the
  tool, the entity and the error of a Home Assistant call (TASK-210.27).
- A turn shows its steps as a timeline, and a step shows its attributes, its
  cost and its messages. The text of the agent shows as text only (TASK-210.27).
- The chat and the panels of a machine agent reload at most once each second,
  also when the agent sends many changes (TASK-210.27).
