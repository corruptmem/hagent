- Code-agent runner: a repository with event triggers can now use
  `debounce_seconds = 0`. With no service call or output write of the
  repository in flight, the runner delivers a change at once, with no
  timer. While a call or write waits for its answer, the trigger holds its
  changes until the answer (at most 2 s) and then decides `own`. The
  default debounce stays 5 s.
