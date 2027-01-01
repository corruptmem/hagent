- Machine agents can show a view in a chat message: a page of their own MCP server
  (MCP Apps), for example a 3D graph that a person can turn. `hagent-cli message post`
  has the option `--view` for it. The view runs in a closed frame with no network, and
  its calls reach only the server of its agent.
- The route `POST api/agents/{id}/machine/mcp` is gone. A view calls its server through
  its message.
