- A machine agent can have more than one inbox. An inbox is a name on an item,
  and it exists from its first use. `GET /inbox?inbox=NAME` and `hagent-cli inbox
  read --inbox NAME` read one inbox. No name means `default`, so the agents of
  today work without a change. Each inbox has its own order, its own limit of
  1000 waiting items and its own 4 long polls (TASK-266.1).
- A program in the machine can add an item with `POST /inbox/items` or
  `hagent-cli inbox add NAME [TEXT]`. With `--key`, a second add makes no second
  item. With `--merge`, the add joins a waiting item with the same name. The new
  kind of the item is `event` (TASK-266.1).
- Limits stop a loop that adds items: 1000 waiting items in one inbox, 10,000
  waiting events of one agent, and 600 adds in 60 s. The operator sees a hit
  limit as the new problem `inbox_limit`. Events never block an item of the
  operator or the app (TASK-266.1).
