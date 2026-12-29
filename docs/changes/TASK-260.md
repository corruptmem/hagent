- A machine agent can ask for the radio permission and for network hosts, as it
  asks for more Home Assistant access. `POST /requests` takes the kinds `radio`
  and `egress`. The operator gets the same card with Approve, Deny and Undo, and
  can approve only some of the hosts. An approval adds exactly the hosts that the
  card showed, or turns the radio permission on. An undo removes only what the
  approval added. The card names each wildcard and each address of the local
  network, and marks each part that the agent has already. The limits count the requests of each kind together (TASK-260).
- hagent-cli has the commands `request create-egress` and `request create-radio`
  (TASK-260).
- The card of a request has a title of the app that names the permission, also in
  the pins. The reason of the agent stands below it as a quote (TASK-260).
- A `null` as `subset` no longer approves the whole request: the app refuses it
  with 400 (TASK-260).
- A repeat of a request during its approval no longer makes a second card
  (TASK-260).
- An older approval that added nothing no longer blocks the undo of a newer one
  (TASK-260).
