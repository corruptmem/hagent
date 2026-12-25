- Rooms in the UI: a person makes a room, adds and removes agents, reads the
  messages and writes. On a phone, the rooms are in the list of chats. On a wide
  window, they are above the agents table. Each room shows its agents, its newest
  message, the unread count and the pause.
- The message box of a room names the agents that a message wakes before you send
  it. Each message shows for each of these agents if it waits, is done, or did not
  wake, with the reason. It also shows which agents did not get the text.
- Management API: each message of `GET api/rooms/{room_id}/messages` has
  `withheld_from`. The channel of the machines does not have this field.
- The panel `/inbox` names a mention in a room and links to the room.
