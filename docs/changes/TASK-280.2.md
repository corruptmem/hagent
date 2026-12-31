- The import of the app no longer loads the library Pydantic AI, so each test process
  starts faster. The start of the providers loads it in a thread, and the event loop
  goes on in that time (TASK-280.2).
