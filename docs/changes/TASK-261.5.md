- Removed the code-agent runner (`hagent_runner`), its unit in the machine
  image, the client library `hagent` and its generator. A machine that exists
  keeps its files. An agent that needs these programs keeps its own copy.
- Removed `update-agent.sh`. The app and this repository never change the agent
  of a machine that exists. The problem `image_outdated` now says to revert the
  machine to a version with a newer image, or to move the agent to a new
  machine.
- Removed the retired tools `knowledge.*`, `operator.ask` and
  `operator.request_call`. No route of the channel used them.
