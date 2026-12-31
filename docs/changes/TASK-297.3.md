- The default agent has four skills: `systemd-services`, `own-code`, `shell-and-sub-agents`
  and `own-context`. They show it how to write services, change itself in safe steps, react
  to events with no model call, serve a page with a link in the header, work with sub-agents and make its own history smaller. The
  operator can switch each one off on the page of the agent.
- The instructions of the default agent are shorter, so each model call costs less. They keep
  all safety rules.
