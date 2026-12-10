- Machine agents: a large model request of one agent no longer delays the events
  of the other agents. Before, one request of 31 MiB could stop the app for half
  a second. The longest measured stop is now 25 ms. The app reads and writes such
  a request in a second Python interpreter.
- Machine agents: a model request with special characters or emoji no longer
  grows on its way to the provider. The largest request now counts with 48 MiB
  for the memory limit. Before, it counted with 208 MiB.
- Machine agents: a model request with a model name of more than 1,000 characters
  gets `bad_request`.
- A command for Home Assistant with many accented letters or emoji now has its
  real size for the limit of 4 MiB. Before, the app counted up to 6 bytes for one
  byte and refused such a command too early.
