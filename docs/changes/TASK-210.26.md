- The `/inbox` panel of a machine agent shows the items that wait and the
  previous items. The operator can remove an item that waits, and the agent
  never gets it. The item stays in the list as "removed". The app refuses the
  remove of an item that the agent already has, or that it waits for (an answer
  or a decision) (TASK-210.26).
- The `/pins` panel of a machine agent shows short cards and the previous pins
  with how they ended. "Answer" and "Review" open the card in the panel. "Show
  in chat" scrolls the chat to the message. The reply field of a notice is gone:
  write in the chat (TASK-210.26).
- The bin of the `/inbox` panel asks in the row of the item before it removes
  it. A double tap removes nothing. The panel also loads more than 200 waiting
  items (TASK-210.26).
- A machine agent reads an inbox item only after it took the item from its
  inbox. Before, it could read a waiting operator message with `GET /messages`,
  and the operator could still remove the message (TASK-210.26).
- The caller of a removed or cancelled invocation does not wait for the start of
  the machine, and the start goes on to its end (TASK-210.26).
