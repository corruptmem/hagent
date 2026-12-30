- The default agent answers invocations while many chat items wait behind a long turn.
- A read of the inbox can take only the items of one kind: `GET /inbox?kind=KIND`
  and `hagent-cli inbox read --kind KIND`.
- An inbox item that arrives while the default agent stops comes back within 30 seconds, not
  after its lease of 2 minutes.
