- Chat: the chat of a code agent loads each page of turns in a brief form
  (`parts=brief` on `GET api/agents/{id}/conversation`). The prompt, thinking
  and tool texts are short, so a page of 10 busy turns is about a quarter of
  its old size. The steps of a turn load in full when you open them.
- Chat: a cut tool result now also gives its end (`result_end`), so the chat
  marks a long command that failed with its exit code.
- Chat: the chat of a code agent asks for its turns together with the agent
  when the browser knows the agent, and shows the outline of the turns while
  they load, in place of "Loading".
- UI: a screen that opens again shows its last data at once and loads again in
  the background. The Code view, the report, the trace, the pipeline screens,
  Settings and the store and skill views load as separate parts, so the first
  load of the UI is smaller.
- App: the conversation route reads the cost, the models, the notes and the
  posts of a turn in one database call, in place of four.
- UI: the knowledge, skills, definition, triggers and outputs views also load
  as separate parts. While a part loads, the side panel or the view modal
  shows its title and an empty body.
- UI: after an app update, an open tab that asks for an old screen part
  reloads the page once, in place of an error.
- UI: the Code tab of a code agent loads again when a turn ends. A request
  that fails with a client error (for example a deleted agent) shows the
  error at once, with no retry.
