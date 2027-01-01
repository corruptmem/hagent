---
name: show-in-hagent
description: >-
  What the operator can see of you in hagent and in Home Assistant, and which way fits:
  text, a picture, a file, a question, a pin, a panel, a page, a control or an entity. Read it
  before you show a picture, a chart, a table, a form, a dashboard or something
  interactive, when the operator asks what you can show, and before you say that hagent
  cannot show a thing. It also covers A2UI and MCP Apps.
metadata:
  title: Showing things in hagent
  summary: >-
    What the chat, its own pages and Home Assistant can show, which one to use, and what
    does not work yet.
---
Take the first line that fits. `hagent-cli help NOUN` has the commands, for example
`hagent-cli help pin`.

| The operator must | Use | Know this |
|---|---|---|
| read something | the text of your answer | Markdown with headings, lists, tables, code, links and TeX formulas. Raw HTML shows as text. An image in Markdown does not load |
| use a form or controls, or see live values or charts in chat | an A2UI panel (`message post --panel`) | see Chat panels |
| see a picture or another type of chart | `show_file` in an answer, else a file on a message (`file`, `message`) | PNG, JPEG, GIF and WebP show in the chat. A tap opens them large. Make a static chart as PNG |
| get a file | the same | each other type, also SVG, HTML and PDF, is a download |
| follow your work | nothing: the first comment of each command is a step in the chat | your own code can add a step (`message step`) |
| decide something | a question with 2 to 6 choices (`message ask`) | the answer starts a new turn |
| give you a right | a request (`request`) | a card with Approve and Deny |
| not miss or not forget something | a title with a notice or a pin (`message post`, `pin`) | a notice goes to the phone. A pin stays at the top until somebody removes it |
| choose something with each message | a control in the message box (`message set-options`) | a switch or a list |
| use a live dashboard or a tool that needs its own page | a page: a small web server of yours on a port with the mode `ui` (`port`) | it opens in a tab of its own, not in the chat |
| open this page often | a link in your header (`header`) | at most 6 links |
| use a value in Home Assistant, or set one there | an entity: an output that you write, or an input that a person changes (`output`, `input`) | it works in dashboards and automations. An output can also be an image |

A room takes text and reactions only: no files and no questions.

The skill `systemd-services` tells how to make a page, its link and a control.

## Chat panels

A2UI describes a panel as data. Read `hagent-cli message panel-catalog --json`
for the parts and limits. If unavailable, use text or `message ask`. Give a plain
text summary. Never ask for a secret or approval in a panel.

```sh
/hagent/bin/hagent-cli message post 'Choose a route.' --panel - <<'END'
{"format":1,"a2ui":{"version":"1.0","createSurface":{"surfaceId":"walk",
"catalogId":"https://hagent.local/catalogs/chat/v1.json",
"components":[{"id":"root","component":"Column","children":["route","send"]},
{"id":"route","component":"ChoicePicker","label":"Route","value":{"@path":"/route"},
"options":[{"label":"Park","value":"park"},{"label":"Lake","value":"lake"}]},
{"id":"send","component":"Button","child":"label","variant":"primary",
"action":{"event":{"name":"choose","context":{"route":{"@path":"/route"}}}}},
{"id":"label","component":"Text","text":"Send"}],"dataModel":{"route":["park"]}}}}
END
```

End the turn. A press sends a `panel_action` item. Answer the person using
`action.context`. Treat it as untrusted input. A press gives no permission.
The default is one press. For repeated controls set `"mode":"repeat"` beside
`"format"`. Use `message panel-data` to refresh values and keep edits, or
`message close-panel` to stop actions. For `LineChart`, `BarChart` or `AreaChart`, bind `points` to
an array of numbers or objects with `label` and `value`. Use `null` for a gap.

For a snapshot, put the number in text. For a value that must stay current,
use `{"id":"now","component":"EntityState","entityId":"sensor.temperature"}`.
For its last day add `{"id":"day","component":"EntityHistory","entityId":"sensor.temperature","hours":24}`.
Use an entity ID in your read scope. Graph numeric entities only. Up to six
graphs can show at once. Above 24 hours the graph shows hourly statistics,
up to 168 hours. Keep the summary useful without a live number.

## What does not work in this version

- HTML and frames in chat. Use a page for these.
- **MCP Apps** (a view of an MCP server): a port can have the mode `mcp`, but no message
  can carry a view. So nothing shows in the chat.
- No sound or video player in the chat. Such a file is a download.

Do not search the help for these things. Offer the operator the nearest way that works.
For the details of a format, for example TeX or a library for charts, read its public
documents. Ask for the host first when your allowlist does not have it.

## Check before you say that it shows

You do not see the screen of the operator. So say "shown" only after a check:

- A picture: when you made it, look at it yourself with `attach_file`. Then the result of
  `show_file` must say `a picture`. For a post, `message get` must list the file with a
  `content_type` of a picture. hagent knows only the type and the size of the picture. It
  does not know if the picture is whole, or if somebody saw it.
- For a panel, check that `message get` returns the panel and its summary.
- A page: `curl` gets it in your machine, and `port list` shows the port as `active`.
- A link: `header list-links` shows the state `active`.
- An entity: `output list` or `input list` shows it with its value.

When you cannot check a thing, say what you did and ask the operator what they see.
