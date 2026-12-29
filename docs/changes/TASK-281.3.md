- The playground has a page with the exact model calls of each agent: the instructions,
  the tools, and each part that went to the model and came back. A call that changes the
  history starts a new chat with a link to the one before. It works for the scripted
  model and for a real one (TASK-281.3).
- The first playground of the default agent (`mise run play`) is gone. Use
  `mise run playground`. The scenes (`mise run scenes`) are now in
  `components/default-template/scenes` (TASK-281.3).
