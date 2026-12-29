- A machine agent can ask for the radio permission and for network hosts, as it
  asks for more Home Assistant access. `POST /requests` takes the kinds `radio`
  and `egress`. The operator gets the same card with Approve, Deny and Undo, and
  can approve only some of the hosts. An approval adds exactly the hosts that the
  card showed, or turns the radio permission on. An undo removes only what the
  approval added. The card names each wildcard and each address of the local
  network. The limits count the requests of each kind together (TASK-260).
- hagent-cli has the commands `request create-egress` and `request create-radio`
  (TASK-260).
