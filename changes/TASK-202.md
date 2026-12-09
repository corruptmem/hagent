- A code agent whose failure fingerprint changes after each reload now
  gets the HA repair issue too. After three issues turns in a row that
  reloaded the code while the failures did not fall (at least as many
  failure fingerprints, and a new one), the app raises the repair issue
  for the agent. The reserved fingerprint `churn:issues_turns` carries it
  in the `blocked` list of the link. It is a notification only. It clears
  after 24 hours with no issues turn, or when you clear it in the app.
  After a clear, four more issues turns of that kind raise it again. The HA
  issue now counts "repair items", so the text fits both a failure class
  and the churn.
  Before, such an agent could run an issues turn every 10 minutes with no
  notification, bounded only by the cost budget.
