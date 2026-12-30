- A web request that the machine refused because its host was not on the list
  now has the action "Allow" in `/report`. A confirmation shows the entry,
  exactly `host:port`, and then the agent saves it to its allowlist. An IP
  address gets a warning that it can be a device of the home.
- A host whose time ended has this action too. It then stays open (TASK-293.16).
