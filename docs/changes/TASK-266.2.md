- A trigger, a question, an access request and a `hagent.invoke` call can name
  the inbox that gets their item. With no name, each item goes to `default`, as
  before. `hagent-cli message ask`, `message finish` and `request create` take
  `--inbox NAME`. The answer and the expiry of a question, and the decision and
  the expiry of a request, go to the inbox of the question or the request
  (TASK-266.2).
- An inbox never blocks another one. Each inbox has its own queue in the router,
  and the minimum interval of 60 s between trigger runs is only for `default`
  (TASK-266.2).
- The /subscriptions panel shows and sets the inbox of each trigger. The new
  route is `PUT api/agents/{id}/machine/subscriptions/{item_id}/inbox`
  (TASK-266.2).
- The link has revision 19: the command `invoke` takes `inbox`. Update the
  integration to use the new field `inbox` of the action. The action refuses the
  field when the app is older (TASK-266.2).
