# hagent management UI

This package is the management UI of hagent (design section 7.2). It is a
React single-page application (SPA) with TanStack Router, TanStack Query
and TanStack Table, built with Vite. `docs/api.md` is the contract with the
app.

## Terms

- **SPA**: a web application that loads one HTML page and changes the
  screen in the browser.
- **Base path**: the URL prefix of the UI. Under Ingress it is
  `/api/hassio_ingress/<token>`. The app sends it in the `X-Ingress-Path`
  header and adds it to `index.html` as a `<base>` element.

## Commands

Run the commands in `frontend/`. `mise run setup` installs the
dependencies with `npm ci`.

| Command          | Effect                                                               |
| ---------------- | -------------------------------------------------------------------- |
| `npm run dev`    | Starts the Vite development server. It forwards `/api` to the app.   |
| `npm run build`  | Checks the types and writes the build to `dist/`.                    |
| `npm run check`  | Runs eslint, prettier, tsc and vitest. `mise run check` runs it too. |
| `npm run format` | Applies the prettier format.                                         |

## Development with a local app

1. Allow local connections in the app options. Write this file to
   `$HAGENT_DATA_DIR/options.json`:

   ```json
   { "ingress": { "allowed_addresses": ["127.0.0.1", "::1"] } }
   ```

   The default allows only the Supervisor address, `172.30.32.2`.

2. Start the app: `uv run python -m hagent_app`. See `app/README.md` for
   the environment variables.
3. Start the UI: `npm run dev`. The development server forwards `/api` and
   the event WebSocket to `http://127.0.0.1:8099`. Set `HAGENT_APP_URL` to
   use another address.

To test the build with the app, run `npm run build`. The app serves
`frontend/dist` when the `ingress.ui_dir` option is empty.

## Rules

- Use relative URLs only. `src/base.ts` resolves each API path against the
  `<base>` element. Never write a path that starts with `/`.
- Build with `base: "./"` (see `vite.config.ts`), so that each asset URL in
  `index.html` is relative.
- Load data with TanStack Query. The change-event WebSocket
  (`src/events.ts`) invalidates the queries.
- The query defaults are in `src/queryDefaults.ts` (TASK-185). A query
  stays fresh for 10 seconds, so a screen that opens again sends no
  request. The cache keeps the data of a closed screen for 30 minutes, so
  the screen opens with that data at once and loads again in the
  background. The change events and a reconnect of the socket mark the
  queries stale, so the cache never hides a change. A screen shows
  "Loading" only when the cache has no data for it. A whole part and a
  full turn (`transcriptPartQuery`, `transcriptFullTurnQuery`,
  `transcriptTurnQuery`) stay only
  2 minutes in the cache (`LARGE_GC_MS`): each can be large. A query does
  not retry a 4xx answer (except 408 and 429), because a retry gives the
  same answer. The end of a turn marks the Code tab queries of the agent
  stale (`codeKeys`): a turn commits to the repository.
- `src/lazyScreens.ts` loads each screen that is not on the first view as
  its own chunk: the Code view, the pipeline screens, the report, the
  trace, the rules, Settings, System health, a knowledge store and a
  skill. The router
  imports these screens only from that file. The creation screen of each
  harness is its own chunk too (`src/harnesses/registry.ts`), and
  `preloadScreens` loads it. The chat
  and the agents list stay in the main bundle. While a chunk loads, the
  screen place shows `PagePending`: no text and no motion. When the
  browser is idle after the first view, `preloadScreens` loads every
  chunk. After an app update, an open tab asks for the old chunk names
  and gets 404. So a screen whose chunk fails to load reloads the page
  once (`src/chunkReload.ts`). A flag in `sessionStorage` stops a second
  reload: then the screen shows the error.
- The browser keeps the kind of each agent that it saw
  (`hagent.agent-kinds` in `localStorage`, `src/api/prefetch.ts`). The
  kind of an agent never changes, but the stored kind can outlive the
  agent. So a 404 of the agent removes the stored kind, and a cached
  agents list without the agent wins over the stored kind. The browser
  also keeps the last harness descriptors (`hagent.harnesses`,
  `src/api/harnessStore.ts`). The descriptors query starts with them and
  loads them again. A screen that picks its view by the harness (the chat,
  the Code tab, the workspace) uses `useAgentHarness`, so it shows its
  view before the agent request ends.
- **Harnesses** (TASK-208.3, design section 6.3). `GET api/harnesses`
  gives the descriptor of each harness. A shared component asks the
  descriptor (`src/harnesses/descriptors.ts`): a feature (`hasFeature`), a
  screen below the Code tab (`hasTab`), a chat command (`hasCommand`) or a
  definition field (`takesField`, `showsField`). It never compares the
  kind of an agent with a kind name. Only the components in the folder of
  one harness (`src/harnesses/<kind>/`) know their kind.
  `src/kindChecks.test.ts` fails on a kind check outside these folders.
- Each harness registers its UI parts in its folder (`index.ts`,
  `registerHarnessUi`). Today a part is the creation screen
  (`/agents/new/<kind>`). `/agents/new` opens the screen of the main part
  of the Create agent button. A new harness adds its folder and one import
  in `src/harnesses/index.ts`; no shared component changes.
- The creation screen (`NewAgentScreen`, TASK-231.3) has a link back to
  the agents, the title, the description line of the harness
  (`newAgentIntro` of its registration, text from `help.ts`) and the kind
  switch: a link to the creation screen of each harness, in the order of
  the Create agent menu. The screen of an unavailable harness shows its
  reason. `NewAgentForm` is a card with the name, the fields of the
  harness, Cancel and Create agent. Its `aside` shows beside the card and
  wraps below it on a phone. The code harness puts the brief guide
  (`BriefGuide`) there. Its field "Brief" is the operator instructions;
  it is optional.
- The Create agent button is a split button (`NewAgentButton`,
  TASK-231.2). The main part makes an agent of the available harness with
  the lowest `new_agent_order`. So when the default harness is
  unavailable, the main part falls back to the next one in that order.
  The menu lists every harness: the harness of the main part first, with
  the mark "Default", then the others in the same order
  (`newAgentMenu`). An unavailable harness shows disabled, with its
  reason. An empty agents list shows "Create your first agent", which
  opens the same harness as the main part.
- An agent of an unavailable harness shows the chip "Unavailable" in the
  agents list, and a note with the reason above each of its screens.
- `src/test/fixtures/harnesses.json` is the body of `GET api/harnesses`
  without the schemas. A Python test keeps it equal to the app, and the
  fake API serves it.
- The agent changes its own definition. The Definition tab
  (`src/screens/definition/`) is a read-only view. The operator changes
  only the on/off state and the operator instructions of a code agent.
  The save of the operator instructions sends the current definition with
  only that field changed. Do not add an edit control for another
  definition field.
- A code agent sets its runtime settings in `[runtime]` of its
  `agent.toml` (TASK-82.2). The definition view does not show these
  fields from the definition (the harness lists them in `other_fields`).
  It shows the `runtime.effective` values of the agent object below the
  definition, read-only. Each such row has a `data-runtime-path`
  attribute.
- Each row of the definition view has a `data-path` attribute: the path of
  its `DEFINITION_FIELDS` entry. The view shows the operator instructions
  and the library skills controls when the kind takes the field. A test
  checks that a row shows each field of `src/test/fixtures/defaults.json`. A Python test keeps that fixture
  equal to `GET api/agents/defaults`, except `budget.daily_usd`, which the
  app takes from the settings.
- Show raw JSON only behind the "Show raw" toggle (`ShowRaw` in
  `src/components/ShowRaw.tsx`). The toggle starts closed. By default,
  `ShowRaw` shows a readable form (`Readable`): named values and lists,
  with no braces and no quotes.
- All help text comes from `src/help.ts`: the labels and help texts of the
  definition view, the settings and the store forms, the introduction of
  each screen and tab (`Intro`), and the explanations of columns and
  status values (`Explain`, `ExplainedHeader`). Do not write help text in
  a component. Write it in ASD-STE100 style and check it against
  `docs/design.md`, `docs/api.md` and the code.
- A screen shows no descriptive paragraph longer than one short sentence.
  An introduction (`Intro`) is one short sentence. The help text of a
  field or a form section shows in a toggletip (`Toggletip`), not on the
  screen. A hidden copy keeps the description of the control for a screen
  reader. A row of the definition view shows its help text as a tooltip.
- `src/help.test.tsx` fails when a definition field (`defaults.json`) or a
  setting (`settings-names.json`) has no help text, or when a settings
  control does not name its help text in `aria-describedby`. A Python test
  keeps both fixtures equal to the app. A new field or setting therefore
  needs an entry in `src/help.ts`. Use `fieldProps` for a `Field`, and
  `HelpText` with `helpId` for a plain control.
- An explanation (`Explain`) and a toggletip (`Toggletip`) are a button
  named "About <name>" and a status region. The text opens below the
  button with a fixed position, so a scroll container does not cut it.
- Never show an API key. The settings API returns only a hint. The key
  field is a password field, and it is empty again after a save.
- A part of an item (more than 20000 characters) is read-only. A save
  sends the whole file, so a save of one part would lose the other parts.
  For the same reason, the editor opens only on the whole text: never on a
  part, a page or a section.
- A file in parts opens in the editor only through "Load whole file to
  edit" (`src/screens/knowledge/wholeFile.ts`, task-54). The UI reads every
  part from the server again, never from the query cache. The load stops,
  and no editor opens, when the parts have different versions, the part
  count changes, or the joined text does not have the UTF-8 size of the
  item, or a part is not there (404). The save sends the version of the
  parts as `base_version`. The editor opens at most 10 parts (200,000
  characters). It refuses a save of a draft above 200,000 characters or
  above 1,000,000 bytes of JSON body: the app refuses a body above 1 MiB.
  A textarea gives LF line ends, so a draft compares with the loaded text
  with LF line ends, and the editor tells the user that a save writes LF. The UI joins the parts itself, so the app needs no
  second read route that skips the part rule.
- The inspect screens read rules only through the rule routes.
- The inspect screens never show an API key or the link secret. The app
  replaces old approval action IDs before it sends a trace.
- Encode each part of an item path with `itemPath` in `src/api/client.ts`.
  Keep the `/` between parts.
- The invocation log (`Invocations`) keeps a fixed end time: `now` of
  the app when the first page loaded, never the browser clock. Its query
  key (`invocation-log`) is not below `inspect`, so a change event does
  not load every page again. The query for the invocations after the end
  time is below `inspect`. The summary (`invocation-summary`) is not: it
  loads again after an event at most every 10 seconds. After a failed
  page, only the Load more button tries again. While the log shows only its
  first page and is at the top, each change event loads that page again
  from now: new invocations show, and a running invocation shows its end.
  Else a button shows the new invocations and scrolls to the top. The
  list renders only the rows in view (`VirtualList`, fixed row height).
  At phone width a row is 84 px high and has three lines: the time, the
  agent, the result and the cost; the source, the path and the duration;
  the preview. Else a row is 60 px high.
- The Outputs tab of an agent (`src/screens/outputs/`, TASK-111) replaced
  the "Changes to HA" tab. The agent route `changes` redirects to it. The
  app computes the state of each output (`freshness`); the UI does not
  compute it again. The history chart is an inline SVG with no chart
  library. A numeric output (from its spec: `isNumeric`) gets the chart;
  every output gets the list of writes. "Other HA actions" reads the audit
  view `actions`. A confirmation or a shadow write sends no `outputs`
  event, so a finished invocation also refreshes the outputs of its agent.
- TASK-245: the card "Entities the agent changed" (`ChangedEntities`) is
  in the Outputs tab and in the /outputs panel of a machine agent. It reads
  `GET api/agents/{id}/outputs/changed`, and the HA catalogue for the name
  and the state. A press on a row opens its calls inline below the row.
  The card reads the list only while it is open, 500 targets for each
  page ("Show more entities"). The list and the histories have their own
  query key (`changedEntities`), not the outputs key: the `outputs` events
  and the invocation events do not refetch them. They refetch when a
  section opens again after 60 s (`CHANGED_STALE_MS`). A time that is not valid shows as
  "unknown time" (`validTime`), because the date format throws on it.
  The /outputs panel of a machine agent collapses each card at first
  (native `details`). Its inline history of an output shows the chart for
  a numeric output, else the last 10 changes, never the full list of
  writes.
- The trace side panel uses `Trace` with `compact`: the tool calls, each
  large result and the provider call tables open only on request
  (`LazyDetails`). At 720 px wide or less, the panel fills the screen and
  the list hides.
- The chat of a code agent (TASK-104) shows each wake reason as a bubble
  on the user side. Each kind has its own colour (`wake-<kind>`). The
  operator message keeps the operator bubble. The steps between two texts
  of the model show as one summary line (`screens/chat/steps.ts`). The UI
  builds the line from the parts and their counts. No model writes it,
  and the app does not record it. The line keeps the count of failed
  calls and each model other than the model of the turn.
- Each tool call shows a friendly name from `src/toolNames.ts`, never the
  raw tool name. `src/toolNames.test.ts` fails when a tool of
  `src/test/fixtures/tool-names.json` has no entry. A Python test keeps
  that fixture equal to the tools of a code turn.
- The chat of a code agent has no intro, no long notes and no button for a
  new conversation. A note is a short label with a tooltip.
- The pins of a code agent (TASK-158, `src/api/pins.ts`,
  `src/screens/chat/Pins.tsx`): the chat shows the open pins in a bar
  above the turns, and marks each pinned message. Reply, Reply and unpin,
  and Unpin act through the pin routes only. A reply goes through
  `api/agents/{id}/pins/{pin_id}/reply`, never through the chat route, so
  the app adds `reply_to`. The app takes the HA user from the Ingress
  header. The titles and the pinned messages are agent text: show them
  as plain text, except a post, which shows as Markdown as a reply does.
  The `pins` change events reload the pin queries. The agents list shows
  the open pins of all agents (`PinnedList`) and a badge on each agent.
- The chat of a code agent loads each page of turns in the **brief
  form** (`parts=brief`, TASK-185, `docs/api.md`): the prompt, thinking
  and tool texts are short. The closed steps bar needs only the kinds,
  the statuses, the times and the end of a cut result (`result_end`).
  When the operator opens the steps bar of a brief turn, `TurnSteps` loads
  the turn with the texts of the full list once
  (`transcriptFullTurnQuery`), and shows the brief parts until it is
  there. Only the parts come from the full turn: the head page stays the
  source of the cost, the models and the posts. A running turn shows the
  polled turn, which is not brief. Until the first poll returns, the
  running turn comes from the brief head page. A turn that ends while
  the chat polls it is in the cache in the full form, so the open steps
  keep their texts at the end of the turn.
- The chat route starts the request of the newest turns together with the
  agent request when the kind of the agent is known (`prefetchChat`) and
  its harness has the feature `conversation`. The stored descriptors give
  the feature at once; with none, the request waits for the descriptors.
  With no known kind it waits for the agent: a pipeline agent never reads
  the conversation. While the first page loads, the chat shows the
  outline of two turns (`TurnsSkeleton`), not the word "Loading". The
  outline is inside the scroll box, so the box does not move when the
  turns replace it (no layout shift). Until the agent request ends, Send
  waits (`agentLoading`): the agent can be off.
- The chat loads the newest timeline page (the **head page**) with a key
  below `inspect`, so the `invocations` change events update it. While a
  message is queued or running, the head page also polls every 2 seconds.
- The older pages load once, on scroll up, with a key below
  `chat-history`. A change event does not refetch them: a refetch of an
  infinite query fetches every loaded page again, which a long history
  cannot afford. The screen merges the head page and the older pages by
  entry key. Each new read of the head page goes into a bridge list, so
  entries that leave the head page stay. When more new entries than one
  page arrive between two reads, the screen loads the pages below the
  new head page until they meet the bridge. A failed older page does not
  load again on its own: the top row offers "Try again".

### Chat screen

The chat screen (`src/screens/Chat.tsx` and `src/screens/chat/`) is a
conventional chat (task-44).

- **Virtual list**: a list that renders only the rows near the view.
  `@tanstack/react-virtual` measures each row. Its `anchorTo: "end"`
  mode keeps the rows in the view still when older pages arrive above
  them. `followOnAppend` keeps the view at the bottom when new entries
  arrive and the view is at the bottom.
- The newest entry is at the bottom. The message box is under the list.
  A send always scrolls to the bottom, and the message shows as a
  pending bubble until the timeline holds its turn.
- When the view is not at the bottom, "Jump to latest" shows. It says
  "New entries" when an entry arrived below the view.
- Older pages load when the view comes near the top, and when the list
  does not fill the view. "Load older entries" at the top does the same
  for the keyboard.
- Chat messages are bubbles: the person on the right, the agent on the
  left. Other sources (schedule, event, review, rule, automation,
  Assist) are one-line rows that open to their result and trace link.
- Each tool call is a closed line with its name and status. A turn
  shows its first three tool calls and the rest on request. Long texts
  and tool results show their start and "Show more".
- A closed row renders only its summary line, so a long history stays
  fast.
- `src/components/Markdown.tsx` is the one Markdown renderer. It renders
  agent replies and the workspace preview (with `softBreaks`, which joins
  the lines of a paragraph). It builds React
  elements only (except KaTeX output, see below), so raw HTML shows as
  text. A link opens only an
  `http:`, `https:` or `mailto:` address.
  Each inline token looks at most 500 characters ahead on one line,
  quotes and lists nest at most 10 levels, and a text over 64 KiB shows
  as plain text. The parse is memoised, and an error boundary shows
  plain text when a render fails.
- The renderer typesets TeX maths with KaTeX (TASK-250). Inline maths is
  `$…$`, `$$…$$` or `\(…\)` on one line. Block maths is `$$…$$` or
  `\[…\]` at the start of a line. A block can span lines, and can sit in
  a list item or a quote. A block with no closer before a blank line is
  text. An inline `$` opens only before a non-space and closes only after
  a non-space and not before a digit. The next unescaped `$` closes, or
  the opener is text. So "$5 and $10" stays text. `\$` is
  a dollar sign. Code spans and code blocks hold no maths, and emphasis
  never ends inside maths.
- KaTeX is a separate chunk (`src/components/math/katexRender.ts`, with
  its CSS and fonts). `MathTeX` loads it with a dynamic import when the
  first expression shows, and `loadMath` keeps the one import. Until it
  loads, the expression shows its source as code. The main bundle must
  never import KaTeX.
- KaTeX output is the one HTML that the renderer inserts. `renderTex`
  refuses each command that needs trust (`\href`, `\url`,
  `\includegraphics`, `\html…`) and sets `maxSize` and `maxExpand`. A
  parse error, a refused command and an expression over 2,000
  characters (`MAX_TEX`) show the source as code. One text typesets at
  most 200 expressions (`MAX_MATHS`); each further expression shows its
  source. Display maths scrolls sideways on a narrow screen.
- The chat fills the window below the top bar, in one centred column.
  The composer sticks to the bottom. While a turn runs, Stop shows next
  to Send (`POST api/agents/{id}/conversation/stop`).
- A bubble shows its tool calls first, then the reply, then a footer
  with the clock time, the cost, the trace link and the status. A
  finished turn ("Done") shows no status chip.
- A day line ("Today", "Yesterday", a date) is its own row above the
  first entry of each local day. The oldest loaded entry gets a line
  only at the start of the history, so an older page never moves the
  rows in view.
- While the view is at the bottom, it follows a last row that grows (a
  running turn that gets its reply).
- One status region announces the end of the newest turn. The rows have
  no live region, because the virtual list mounts rows again on scroll.
- jsdom has no layout. `src/test/layout.ts` gives the chat scroll box
  and its rows sizes in tests, and keeps `scrollTop` and `scrollTo`.

### File explorer

The workspace screen and the knowledge store view share one file explorer
(task-45, task-49). `src/components/explorer/` holds it:

| File             | Content                                                                                                                                |
| ---------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `Explorer.tsx`   | `Breadcrumbs`, `FolderTable` (sortable columns, row groups, row actions), `FolderPager` ("Load more") and `ExplorerLayout` (the grid). |
| `FolderTree.tsx` | The folder tree. Each open node calls the `useLevel` hook of the screen, so the tree loads one folder page per open node.              |
| `hooks.ts`       | `useTreeState` (the open nodes) and `useFolderSort` (the sort of the open folder).                                                     |
| `FileBody.tsx`   | The text renderers: Markdown through `Markdown`, JSON as a tree, CSV as a table, plain text. Markdown over 64 KiB shows as plain text. |
| `paths.ts`       | Path helpers and `previewKind`.                                                                                                        |

- The route keeps the open folder and the selected file in the URL search
  (`path`, `file`).
- The server sorts and pages each folder (200 entries a page). The screen
  never loads a whole workspace or store.
- Each screen gives its own columns, its tree hook and its preview. The
  workspace preview reads a file by byte range. The knowledge preview
  (`ItemPreview`) reads an item, a part, a page or a section, and moves
  through the outline of the item.
- The CSS classes keep the `ws-` prefix. A screen puts the explorer in an
  element with the `ws` class.
- Item text is agent-written. It renders through `FileBody` only.

## Defaults and reset

A setting with no stored value uses its default. `GET api/settings` gives
the stored values in `settings` and the defaults in `defaults`. A field
shows the value in use. When the stored value differs from the default,
the field shows "Revert to default". A revert stores `null`: the setting
then follows its default, also after an app update changes it.

"Reset all settings" loads a preview from the API and lists each change
before the person confirms. "Reset all settings" keeps the API keys and the
embedding model of each agent type unless the person selects them.

## Settings pages

The settings are in `src/screens/settings/` (TASK-231.4). A sidebar shows
the categories, and each page has the stable URL
`/settings/<scope>/<page>`. A scope is `general` or the kind of an agent
type. The old URL `/settings?tab=<scope>` opens the first page of the
scope. At phone width, one page selector takes the place of the sidebar.

| File           | Content                                                                    |
| -------------- | -------------------------------------------------------------------------- |
| `Settings.tsx` | The screen: the sidebar, the open page and "Reset all settings".           |
| `pages.ts`     | The list of pages of General and of an agent type, in the sidebar order.   |
| `parts.tsx`    | `SettingCard`, and the fields that save themselves.                        |
| `usePatch.ts`  | The save of a change. The saves run one after the other.                   |
| `general/`     | One file for each General page, and the model labels card.                 |
| `agentTypes/`  | The pages of an agent type. `Limits.tsx` holds the pages of number fields. |

To add a page, add it to `pages.ts`. The list names no agent type: an
agent type shows a page when it has a setting of the page. The Knowledge
page shows for an agent type with the feature `knowledge_stores`. When the
descriptors do not load, its URL stays and the screen shows the error.

A card has one save level:

- A field saves itself (`SelfSaving`). It has its own Save. "Revert to
  default" shows when the stored value differs from the default.
  `NumberSetting` is the number field. `PlainNumber` is a setting that is
  one number. `NumberParts` is a setting that is an object of numbers: each
  part saves itself and keeps the other parts.
- A card with no such field has one Save (`save` of `SettingCard`). When
  the card has a row that it cannot save, `blocked` gives the reason. The
  reason shows beside Save, and Save is off.

No page shows a "Default:" line. The "?" toggletip and the description
for a screen reader name the default.

The pages of an agent type (TASK-231.5):

- `ModelSet.tsx` shows a set of models as chips: the allowed models and the
  decision models. `modelEntries.ts` reads the text that a person types.
  Enter adds a chip, and Save stores the set. A built-in decision model
  has a lock and no remove button.
- `JobModels.tsx` shows the job models as a table. The edit button opens
  the row in its place. Each row saves itself.
- `Skills.tsx` shows the finder of skills, then the skills of the library
  and the installed skills with a switch for new agents. The finder is
  `SkillFinder` (`src/components/skills/`), for each screen that installs
  skills. With the prop `agent`, it adds skills to one agent
  (`SkillsPanel` of a machine agent, TASK-210.29). It shows a skill with
  `SkillReview` before Install. The text of a
  skill is hostile: show it with `visible` or `nameText`, never as Markdown.
- `Knowledge.tsx` shows the search mode, the embedding model in use and the
  number of texts that wait for a vector, for one agent type
  (`GET api/knowledge/status?kind=<kind>`). Each agent type has its own
  model. When new vectors cost money, the app refuses the change with an
  estimate, and `EstimateDialog` (`src/components/EmbeddingEstimate.tsx`)
  asks for a confirmation. The request then names the exact `texts` and
  `cost_usd` of the estimate (`confirmedOf`). When the cost went up, the app
  refuses again, and the dialog shows the new amount with a note. The settings
  of a store use the same dialog for a change of its agent type.

An API key shows in masked form with its source. Replace opens an empty
input. Remove shows only for a key that the settings hold, and it asks for
a confirmation.

Some general settings have no field: the prompt cache overrides, the
OpenRouter routing of Claude models and the output limits. They stay settings of the API and of the `providers`
section of `options.json`.
`SETTINGS_WITHOUT_UI` in `src/test/settings.ts` lists them for the tests.

## Look and theme

The UI has its own design system (TASK-73). It does not copy the look of
the HA frontend, but it follows the light or dark mode of HA.

### Terms

- **Design token**: a CSS custom property that holds one design value, for
  example a colour or a spacing step.
- **Parent document**: the HA frontend page that holds the Ingress iframe.
  It has the same origin as the UI, so the UI can read its styles.
- **Scheme**: light or dark.

### Files

| File                         | Content                                                                                                                   |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| `src/theme/fonts.css`        | The faces of the bundled fonts (see the paragraph on fonts above).                                                        |
| `src/theme/tokens.css`       | The design tokens (`--hg-*`): literal values for the light scheme (`:root`) and the dark scheme (`[data-scheme="dark"]`). |
| `src/theme/haTheme.ts`       | Selects the scheme. `main.tsx` calls `startTheme(window)` before the first render.                                        |
| `src/styles.css`             | The component styles. They take colour, type, spacing, radius, elevation and motion only from `--hg-*` tokens.            |
| `src/theme/motion.css`       | The motion: hover and press feedback and the enter animations (see "Motion"). It loads after `styles.css`.                |
| `src/theme/motion.ts`        | The screen fade after a change of the path.                                                                               |
| `src/components/ui/`         | The shared components. Import them from `src/components/ui` (`index.ts`).                                                 |
| `src/theme/contrast.test.ts` | Checks the WCAG 2.2 AA contrast of the token pairs in both schemes.                                                       |
| `harness/`                   | The screenshot harness: the UI against a fake API with synthetic data (see `harness/README.md`).                          |

### Scheme

1. Inside HA, `haTheme.ts` reads the background colour of the parent
   document. It sets `data-scheme` to `dark` when that colour is dark. A
   MutationObserver follows a change of the HA theme at once.
2. Outside HA, `prefers-color-scheme` selects the scheme.
3. `haTheme.ts` copies no HA theme variable. Only the scheme comes from
   HA.
4. The **theme setting** (TASK-161) is Light, Dark or System. General >
   Appearance shows it. The browser keeps it in `localStorage` (`hagent.theme`), so
   each browser has its own setting. Light and Dark fix the scheme.
   System follows steps 1 and 2. A blocked storage keeps the setting for
   the page only.

The **dark scheme** has the look of the design canvas (TASK-231.7). The
page is a neutral grey (`#1c1c21`) with a soft blue field, a soft amber
field and a dot grid of 22 px. The fields are CSS gradients. Each gradient
has nine stops on a cosine curve, so that it has no visible edge. The
**grain** (`src/theme/grain.webp`) is a tile of 112 px with white points of
an alpha of 0 to 4 of 255. It hides the steps between two grey levels. The
grain, the grid and the fields are one fixed layer (`body::before`) with no
blend mode, so that a scroll does not paint the page again. The layer takes
no pointer event.

The section "The look of the design canvas" at the end of `styles.css` has
the rules of the dark scheme. The surfaces have three kinds:

- **Glass** is a translucent fill with grain, a light edge, a radius of
  20 px and a backdrop blur. Only the table and the empty card of the
  agents list have it. The top bar and the pin bar also have a blur.
- A **card**, a table, a panel and the composer have an almost opaque fill
  and a thin light edge. They have no blur, because many blur layers make
  the scroll of a long transcript slow.
- A **menu** and a **popover** are opaque or almost opaque, with a deep
  shadow.

The shared rules take each fill from a token (`--hg-card-fill`,
`--hg-menu-fill` and so on). The light scheme gives these tokens its solid
colours, so it has no glass. To change a surface, change its token, not the
screen. The `--hg-color-surface*` tokens hold the opaque colour of each
surface over the page. `contrast.test.ts` checks the text on them, and on
the translucent fills over the lightest place of the page.

The **logo** is the `Logo` component: a white house with two eyes on
violet, in the same colours in both schemes. `public/favicon.svg` is the
same drawing for the browser tab. `Logo.test.tsx` fails when the two differ.

The UI bundles two variable fonts from the npm packages
`@fontsource-variable/inter` and `@fontsource-variable/jetbrains-mono`
(TASK-162). `src/theme/fonts.css` declares their faces, copied from the
packages with one change (see below). The CSS files of the packages are
not imported. Vite copies the font files into the build, with relative
URLs, so that the fonts load through the HA Ingress path. Each font file
covers one script (`unicode-range`), and the browser loads only the files
that a page needs. `--hg-font-family` and `--hg-font-family-code` name the
bundled font first and then the system fonts.

The faces use `font-display: optional` (TASK-183). The browser waits
about 100 ms for a font. When the font comes later, the page keeps the
system font until the next load. So the text never changes its font
after the first paint, and a long chat does not move. `index.html`
preloads the Latin Inter file, so that it is ready in time. With the
package rules (`swap`), a chat of 300 turns moved by a cumulative layout
shift (CLS) of 0.14 on its first load. With the new rules it is 0.03, and
that rest does not come from the font. CLS is the browser measure of
unexpected layout movement.

### Tokens

| Group     | Tokens                                                                                                                                          |
| --------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| Surface   | `--hg-color-bg`, `-surface`, `-surface-raised`, `-surface-sunken`, `-surface-code`, `-nav-bg`, `-nav-text`                                      |
| Text      | `--hg-color-text`, `-text-muted`, `-text-disabled`                                                                                              |
| Primary   | `--hg-color-primary`, `-primary-text`, `-primary-fill`, `-primary-fill-hover`, `-on-primary`, `-primary-tint`, `-primary-tint-strong`, `-hover` |
| Status    | `--hg-color-{error,warning,success,info}`, with `-text` and `-tint`; `--hg-color-neutral-tint`; `--hg-color-accent-text` (chart)                |
| Lines     | `--hg-color-divider` (decorative), `--hg-color-border` (card), `--hg-color-border-control` (3:1), `--hg-color-focus`                            |
| Diff      | `--hg-color-diff-add`, `-diff-del`, `-diff-hunk`                                                                                                |
| Type      | `--hg-font-family`, `--hg-font-family-code`, `--hg-font-size-{xs,s,m,l,xl,2xl,code}`, `--hg-font-weight-{normal,medium,semibold,bold}`          |
| Spacing   | `--hg-space-1` to `--hg-space-6` (4, 8, 12, 16, 24, 32 px)                                                                                      |
| Radius    | `--hg-radius-s` (4), `-m` (6), `-card` (12), `-dialog` (14), `-pill`                                                                            |
| Fill      | `--hg-{card,menu,popover,tile,step,track,selected,icon-tile,aside,field,button}…` (backgrounds), `--hg-glass-*`, `--hg-grain` (dark only)       |
| Elevation | `--hg-card-border`, `--hg-elevation-card`, `--hg-elevation-menu`, `--hg-elevation-dialog`                                                       |
| Motion    | `--hg-duration-fast`, `--hg-duration`, `--hg-easing`. `prefers-reduced-motion` sets each duration to 0. See "Motion".                           |
| Size      | `--hg-control-height` (36), `--hg-control-height-s` (28), `--hg-nav-width`, `--hg-content-max-width`, `--hg-form-max-width`                     |

A new text colour needs a pair in `contrast.test.ts`. The test fails when
a pair is below 4.5:1 (text) or 3:1 (a control, a chart bar, the focus
ring).

### Motion

Motion is short and quiet (TASK-184). Each transition and animation
takes its time from `--hg-duration-fast` (120 ms) or `--hg-duration`
(200 ms) and its curve from `--hg-easing`. `prefers-reduced-motion` sets
both durations to 0 ms, so the motion stops. A pressed button does not
shrink then.

- An animation changes only opacity and the `translate` and `scale`
  properties. It never sets `transform`, because a virtual chat row keeps
  its position in its inline transform. No animation changes the layout.
- Buttons, links, rows and menu items change colour with a transition. A
  compact button shrinks to 97 % while it is pressed. A row-wide button,
  a menu item and a text link do not shrink.
- A popover, a menu, the slash palette, a toggletip and a dialog fade in
  when they open. The side panel of a slash-command view slides in from
  the right, and the full-screen modal of a view fades in. They mount on
  open, so a keyframe is enough.
- An open step bar, the calls of an open step group and the content of an
  open `details` element fade in. The close is immediate.
- A **fresh row** is a chat row that arrives at the end of the list after
  the first load. Only a fresh row fades in (`useFreshKeys` in
  `src/components/ui/`). The first load, an older page, a refetch, more
  than three rows at once and a row that replaces a pending row do not
  animate. The row loses its class at the end of its animation, so a
  virtual row that mounts again after a scroll does not animate again.
  A list from the cache becomes ready only after its background refetch
  (`freshReady`), so the rows that the refetch adds do not animate.
- When the path changes, the page under the top bar fades in
  (`src/theme/motion.ts`). A change of the search only does not fade.
  While a screen chunk loads (`PagePending`), the fade waits for the
  screen.

### Components

| Component      | Use                                                                                                                         |
| -------------- | --------------------------------------------------------------------------------------------------------------------------- |
| `PageHeader`   | The title row of a screen, with actions or labels on the right.                                                             |
| `Card`         | A surface with an optional title and actions. A `fieldset` and a `.panel` have the same look.                               |
| `Tabs`         | A tab bar of router links with an underline on the active tab. It scrolls sideways at phone width and shows the active tab. |
| `TabGroup`     | A group of tabs. A thin line separates the groups. The group name is the accessible name.                                   |
| `TableWrap`    | The container of each `table.data`. At desktop width a long table scrolls inside it, and its header stays in view.          |
| `CodeBlock`    | JSON or text on the code surface. It scrolls when the content is long.                                                      |
| `StatusChip`   | A status pill with a dot: `neutral`, `info`, `success`, `warning`, `error`. `statusTone` maps a status word to a tone.      |
| `Icon`         | A 16 px line icon. It is decoration only (`aria-hidden`).                                                                   |
| `Dialog`       | A modal dialog. It moves the focus in, keeps Tab inside, closes on Escape and gives the focus back.                         |
| `LazyDetails`  | A collapsible that renders its content only when it opens. Every `summary` shows a chevron that turns when it opens.        |
| `Loading`      | The loading state (`role="status"`). `inline` puts it in a line, for example "Uploading…".                                  |
| `EmptyState`   | The text for an empty list.                                                                                                 |
| `ErrorMessage` | The error state (`role="alert"`).                                                                                           |
| `Toast`        | A short result message at the bottom of the window. Success and info close after 5 s. An error stays until it is closed.    |

Classes for the other patterns:

- Buttons: `button` (default), `.primary`, `.danger`, `.small`, `.link`.
  In a table row, `.actions button.small` is quiet and shows its frame on
  hover.
- `.badge.path-badge`: the path of an invocation, a coloured square and a
  word. The colours are the colours of the invocation chart.
- `.cell-sub`: a second, quiet line in a table cell, cut to one line.
- `.truncate`: one line with an ellipsis. Give the full value as `title`.
- `.code-diff`: a unified diff with a tint for each added and removed line.

### State rules

- Loading: show `Loading`. Do not show an empty table.
- Error: show `ErrorMessage`. Do not show the list below it.
- Empty: show `EmptyState`.
- Saving: disable the button and set `aria-busy` while the mutation runs.
  The button then shows a spinner.
- Result: a screen can show a `Toast` for the result of its own action.
  The toast is never the only copy of an error. No screen shows a toast
  yet, because no screen shows a result message today.

### Layout rules

- The **top bar** (TASK-161) is the only navigation. It holds the logo
  (a link to the agent list), the agent drop-down, the tabs of the agent
  (Chat, Code, Report), the status pill and the settings gear. There is
  no sidebar and no bottom bar.
- A page that is not an agent page (Home, Health, New agent, Settings)
  shows only the logo at the left of the top bar (TASK-231.10). It has no
  agent drop-down.
- A harness that registers `tabPanels` (`src/harnesses/registry.ts`) has no
  tab strip. Its chat panels hold the content of the Code and Report tabs,
  and the routes of the tabs open the chat with these panels
  (TASK-231.10). Today the machine harness does this.
- The **status pill** (TASK-231.1, `src/screens/health/StatusPill.tsx`)
  shows Healthy, Slow or Stalled and the current pause in ms, each
  second. It replaces the connection status: with no open change-event
  socket it shows Connecting or Offline. Hover or focus opens a popover
  with the last 40 s, the now, average and slowest values, and a link to
  System health. On a touch screen the first tap opens the popover and
  the second tap opens the page. A click that opens the page closes the
  popover. `docs/api.md` ("Change events") gives the thresholds;
  `src/pulse.ts` holds them.
- The **pulse chart** (`src/screens/health/PulseChart.tsx`) has a
  square-root scale. The top of a chart is its largest value, but at
  least the stall threshold. So a short pause stays visible next to a
  long stall, and a long stall shows its size.
- The **pulse store** (`src/pulse.ts`) keeps the pulses of the change-event
  socket outside React. Only the pill and the System health page read it
  (`usePulse`), so the pulse of each second renders only them, never the
  other screens. A pulse invalidates no query.
- At 720 px wide or less (the **phone width**, `PHONE_QUERY`), the tabs
  of the agent move to a second row of the top bar.
- At phone width, each control is a **touch target** of at least 44 by
  44 px. A touch target is the area that takes a tap. Buttons, text
  fields, selects, tabs and collapsible lines grow to 44 px. A small
  control (an About button, a switch, a text link) keeps
  its look and gets an invisible `::after` box around it. The section
  "Touch targets at phone width" at the end of `src/styles.css` holds
  these rules. Add a new small control to it.
- A visible control is above the invisible boxes (`z-index: 1`): where a
  box meets a neighbour, the neighbour takes the tap. Give a small control
  room on each side, so that its box keeps 44 px.
- Run `harness/shots.mjs` after a layout change. At phone width it taps
  each control and reports each tap area under 44 px, and each element
  that the window cuts at the right edge.
- The agent drop-down shows each agent with its kind, its mode (Off,
  Shadow or Live) and its cost today. It also links to the agent list
  and to New agent.
- The introduction of a screen (`Intro`) shows two lines and a "More"
  button. The whole text stays in the document for a screen reader.
- The code-agent chat (`Transcript`) shows each turn as a block. A
  marker above the turn says what started it: "Responding to operator",
  "Trigger" or "Resumed". The steps between two texts are one summary
  line. The line opens to the steps. A group with a running or a failed
  step opens by itself. The reply shows in full size, then the footer.
  A message of the operator is a bubble on the right.
- A trigger fire is a **trigger card** (`TriggerCard`): the type, the
  ID, the fire time and the instructions. "Details" shows each field
  that came with the fire: the delivery, the schedule or the watched
  entities, the merged fires, the changes or events, the note, and the
  other data as one JSON line. That line is the only raw JSON of the
  chat.
- Numbers in a table cell or a figure use the `num` class: tabular
  figures, right-aligned in a table. Use `formatCount` (thousands
  separators), `formatTokens` (for example "15.3M"), `formatUsd`, `ago`
  ("5 min ago", the full time as title), `clockTime` (a time with
  seconds, for the inspect screens) and `chatTime` (a time of the chat)
  from `src/screens/inspect/format.ts`. Show words, not API identifiers
  (for example "Agent turn", not `agent_turn`).
- A `table.data.cards` table shows each row as a card at phone width.
  Each cell needs `data-label` and a `col-<column>` class.
- Key figures of a screen are a `dl.figures` list of tiles.
- Nothing may make the page scroll sideways. Put each table in
  `TableWrap`. A long code or diff line scrolls inside its box. A scroll
  container takes the keyboard focus only while it scrolls
  (`useScrollFocus`).
- Every control shows a focus ring (`:focus-visible`).

## Screens

| Path                                                                     | Screen                       | Content                                                                                                                                                                                                                                                      |
| ------------------------------------------------------------------------ | ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `agents`                                                                 | `AgentsList`                 | The agents and the open pins. Create, copy, turn on or off, delete.                                                                                                                                                                                          |
| `agents/new`, `agents/new/<kind>`                                        | `NewAgentScreen`             | The creation screen of a harness. `agents/new` opens the one of the default harness.                                                                                                                                                                         |
| `agents/<id>`                                                            | (redirect)                   | Opens the chat of the agent.                                                                                                                                                                                                                                 |
| `agents/<id>/chat`                                                       | `Chat`                       | The chat with the agent (see "Chat screen" and "Slash commands"). `?view=<name>` opens a slash-command view.                                                                                                                                                 |
| `agents/<id>/code`                                                       | `CodeView`, `Pipeline`       | The repository of a code agent (see "Code view"). The pipeline of a pipeline agent. For a harness with `tabPanels`, the chat with its Code panel.                                                                                                            |
| `agents/<id>/report`                                                     | `Report`                     | The totals of the last 24 hours, the cost of each day (7 or 30 days) and the runs. `?trace=<id>` opens a trace in a side panel. For a harness with `tabPanels`, the chat with its Report panel, or the trace page.                                           |
| `agents/<id>/invocations/<id>`                                           | `Trace`                      | One invocation: inputs, the rule spec or the agent turns with their model messages, each tool call with its scope decision, each compaction, the result and the cost.                                                                                        |
| `agents/<id>/pipeline`, `versions`, `rules`, `rules/<rule>`, `workspace` | pipeline screens             | The screens of a pipeline agent (`tabs`). Another agent opens its definition view.                                                                                                                                                                           |
| `knowledge`, `knowledge/<id>`                                            | `KnowledgeList`, `StoreView` | The stores and one store in the shared file explorer (see "File explorer"). The `/knowledge` view of the chat shows the stores of the agent type.                                                                                                            |
| `skills`, `skills/<id>`                                                  | `SkillsList`, `SkillView`    | The skills. The `/skills` view of the chat shows the list too.                                                                                                                                                                                               |
| `health`                                                                 | `Health`                     | The System health page (TASK-231.1): the responsiveness (live, each second), the memory of the host, the database, the code sandbox check, the card of each harness (`health` in `src/harnesses/registry.ts`, for example the machine disks) and the stalls. |
| `settings/<scope>/<page>`                                                | `Settings`                   | The settings: General (Appearance, Providers, Pricing, Notifications, System) and the pages of each agent type. See "Settings pages".                                                                                                                        |

The routes of the removed tabs (TASK-161) redirect:

| Old route                                   | New place               |
| ------------------------------------------- | ----------------------- |
| `agents/<id>/goal`                          | `chat?view=goal`        |
| `agents/<id>/outputs`, `changes`            | `chat?view=outputs`     |
| `agents/<id>/schedules`, `triggers`         | `chat?view=triggers`    |
| `agents/<id>/permissions`                   | `chat?view=permissions` |
| `agents/<id>/definition`                    | `chat?view=definition`  |
| `agents/<id>/invocations`, `cost`           | `report`                |
| `agents/<id>/test`, `requests`, `approvals` | `chat`                  |
| `inspect`, `inspect/...`                    | `agents`                |

### Pipeline tab

The **core** is the definition: the user owns it, and the Definition tab
edits it. The **pipeline** is the part that the agent owns (ADR
2026-11-22). The Pipeline tab (`src/screens/Pipeline.tsx`) shows it.

- The tab is read-only, apart from the rollback. The rule screens change
  one handler.
- The handler statistics come from one request,
  `GET api/agents/{id}/pipeline/stats` (the current version of each
  handler). Rule coverage leaves out review invocations, so it does not
  fit model-call handlers on a review schedule.
- "Changes in <n>" loads the diff from version n-1 to version n. The
  query never leaves out `to`, so the cache of a diff never goes stale.
- The history and the rollbacks list load 100 entries, and "Load more"
  asks for 100 more, up to the route limit of 1000.
- The rollback dialog sends the reason only when it is not empty. While
  the request runs, Cancel and Escape do not close it, so its result or
  error stays in view. It shows the error of the app, for example 422
  `not_allowed` when the current core forbids a model of the target
  version.
- The queries are below `["pipeline", <agent ID>]`. A `pipeline` event
  of the agent, and a `rules` event with its `agent_id`, reload them. A
  finished invocation of the agent reloads only the statistics. The
  event hook collects the refreshes of a burst of events for 300 ms and
  then reloads each agent once.
- The trace shows the handler chain of the invocation (`HandlerChain` in
  `src/screens/inspect/Trace.tsx`), in the full page and in the side
  panel. A step with a model turn has a button that scrolls to the turn
  panel and moves the focus there. It is not a `#` link: under Ingress,
  the `<base>` element makes such a link open the root of the app. The
  turn IDs take a `useId` prefix, so two traces on one page never share
  an ID.

### Agent view navigation

An agent has three tabs in the top bar: Chat, Code and Report
(TASK-161). A harness with `tabPanels` has none (TASK-231.10). The slash commands of the chat replace the other tabs (see
"Slash commands").

- The Code tab of a pipeline agent shows its pipeline.
- The Code tab shows the repository when the harness has the tab
  `repository`, else the pipeline when it has the tab `pipeline`. Else it
  opens the definition. Each other screen below the Code tab
  (Pipeline, Rules, Versions, Workspace) shows only when the descriptor
  names it (`HarnessTab`, TASK-66.13.2, TASK-208.3). For another agent,
  these routes open the definition and send no request of the screen.
- The definition view hides the `hidden_fields` of the descriptor (the
  common fields that the harness does not read) and its `other_fields`
  (the harness fields of other harnesses). A field that the code runtime
  starts to read must leave the `hidden_fields` of the code harness
  (`app/src/hagent_app/harness/kinds.py`).

### Slash commands

A **slash command** is a command that the operator types in the chat
composer after "/" (TASK-161). `src/screens/chat/views.ts` lists them. A
command never goes to the agent.

- Type "/" to open the palette. The palette groups the commands (Look,
  Configure, Mode, Context). The arrow keys move, Enter or Tab runs,
  Escape clears.
- A **view** command opens a view. The route keeps the view in
  `?view=`. The views use the screen components of the old tabs.
- A **side panel** is a panel right of the chat. It does not cover the
  chat: the operator can read, type and send while it is open (TASK-183).
  A window of 1000 px or wider shows each view in a side panel
  (`SIDE_PANEL_QUERY` in `src/screens/chat/views.ts`). The chat needs
  about 560 px for its composer toolbar, and the panel needs at least
  420 px. The panel is 42 % of the window, from 420 px to 720 px.
- When the composer opens the side panel, the focus stays in the
  composer, so the operator can type on. A status region announces the
  panel ("Goal is open in the side panel."). When something else opens
  it, for example a link, the focus moves to its title. Escape in the
  panel, Escape in the composer with no open palette, or the close button
  closes it. The focus then goes back to the composer.
- A narrower window shows each view as a full-screen modal. The focus
  moves into the modal and stays inside. Escape or the close button
  closes it, and the focus goes back.
- The side panel and the modal are one element (`ViewBox` in
  `ChatViews.tsx`). A resize across 1000 px changes only its classes, its
  role and its focus rules. The view stays mounted, so unsaved input
  stays.
- Escape on an inner popup (a toggletip, a menu) closes only that popup.
  The popup marks the event as handled (`preventDefault`), and the panel
  and the modal ignore a handled Escape. The toggletip listens in the
  capture phase, so it sees Escape before the React handlers.
- A view in the side panel takes its phone layout: `NarrowBox` makes
  `usePhoneLayout` true, and the panel body is a CSS container for the
  `@container (max-width: 720px)` rules. The Outputs, Triggers and
  Knowledge views then show cards, not a wide table.
- An **action** command runs at once: `/shadow`, `/enable` and, for a
  pipeline agent, `/review`. `/live`, `/disable` and `/compact` ask
  first. One status line shows the result.
- A command with `harness: true` (`views.ts`) shows only for an agent of
  a harness that names it in `commands`: today `/goal`, `/plan`,
  `/shadow` and `/live` for code agents, and `/review` for pipeline
  agents.

### Chat of a machine agent

A harness can give its own chat view (`chatView` in
`src/harnesses/registry.ts`). That view owns the layout of the chat page. The
machine agent has one (`src/harnesses/machine/`, TASK-210.22).

- A **panel** is a view next to the chat. `panels/registry.ts` is the one
  list of the panels. The slash list, the command links, the head of the
  panel and the empty state read it. To give a panel its content, set
  `content` of its entry. A panel with no content shows its `empty` text.
- The open panel is in the address (`?view=`). `aliases` of an entry keeps
  the older names, for example `?view=definition` opens `/status`.
- A panel takes the focus when it opens, at each width. Escape or the close
  button closes it, and the focus goes back. Below 1000 px
  (`SIDE_PANEL_QUERY`) the panel covers the chat.
- A panel that changes the definition uses `changeDefinition`
  (`src/harnesses/machine/changeDefinition.ts`). It makes the change on the
  newest definition again after a `version_conflict`, so that two changes at
  the same time do not lose one. Give it a change, not a definition that the
  panel saw before.
- A **command link** is a known `/word` in the text of the agent. It opens
  its panel and does no action: `PANEL_TITLES` holds no name of an action.
  Code, a path, the label of a link and an unknown word stay text. The
  Markdown component makes the links only inside `MarkdownCommands`.
- The options of the harness (`ComposerTools.tsx`) stand in the tool row of
  the message box. A choice is a menu button with the label and the value
  ("Model Fast"). Its menu (`role="menu"`, one `menuitemradio` for each
  choice) shows the hint of each choice under its label. The hint is
  machine text: it shows as plain text. The menu is in a portal on the
  body, so the scroll box of the options does not cut it. The arrow keys,
  Home and End move the focus; Escape closes the menu and gives the focus
  back to the button (TASK-210.41).
- At phone width all composer controls stay on one row. A choice shows only
  its value. The model chip and the options give way first; the options
  then scroll sideways in their part of the row, and a fade at the right
  edge shows that more follow.
- The budget meter shows the used part of the daily budget as a percent
  ("<1%" below 1 %). Its tooltip has the amount: "0.0014 of 0.25 USD
  today". At phone width the bar hides and the percent stays.
- Each step line has the link "Open the trace of this step". It shows on
  hover and on focus, and always on a touch screen. It opens `/trace` at
  the turn of the step.
- The pins button is the top bar part of the harness (`topBar` in the
  registry). It is red when an open pin is `critical`.
- The chat follows a new entry or more draft text only while the view is at
  the bottom (48 px slack, `END_SLACK` in `src/screens/chat/scroll.ts`, the
  same as the chat of a code agent). While the operator reads older entries,
  the view stays put and the jump button (`chat-jump`) shows "N new
  messages": the message entries below the newest entry that the operator
  saw at the bottom. A step, a request, a wake line and more draft text do
  not count. With no new message the button says "Jump to latest". A status
  region announces the count. A send always goes to the bottom (TASK-249).
- In tests, `layout.machine` (`src/test/layout.ts`) gives the machine chat
  list a content height, because the list is not virtual.
- `entries.ts` groups the entries into rows. The time and the cost of a turn
  come from the app records (`turn`), never from the agent.
- The screen has no tab strip (TASK-231.10). `/versions` shows the chat
  model and the versions with Revert, Export and Delete. `/report` shows the
  `Report` screen. In the panel a run opens its full trace page
  (`FullTrace` in `src/screens/inspect/fullTrace.ts`), because the side
  panel of the trace belongs to the Report route.

### Model picker

The composer of a code agent has a **model chip** (TASK-161). The chip
shows the model and the reasoning effort of the next messages.

- The picker lists "Agent default" first, then the efforts of the chosen
  model, then a search over the model catalogue of both providers. It
  lists only allowed models with a known price.
- The browser keeps the choice for each agent (`hagent.model.<agent ID>`
  in `localStorage`) until the operator picks "Agent default".
- An effort with no model applies to the chat model of the definition.
- The app checks each choice (`docs/api.md`, "Model and effort of one
  message"). The transcript shows the model of a message under its
  bubble.

### Turns of a code agent

The chat of a code agent (`src/screens/chat/Transcript.tsx`) follows the
design boards Refined-Chat, Refined-States and Refined-Triggers
(TASK-161), and Heating-Live and Turn-Prompts (TASK-162). A **step** is
one tool call. The step count counts only the tool calls. Thinking, text
and notes are not steps.

- A **source** is one wake reason of a turn (`docs/api.md`, "A
  **source** is one wake reason").
- A **turn-start pill** is a centred pill on a divider line
  (`TurnStart.tsx`). It names each source of the turn, with an icon and
  a dot between two sources, and the time when the turn started. A
  chat source keeps its operator bubble above the pill.
- The pill opens the **turn-start card**: one section per source. A
  section has an icon tile, a title, chips, a time and a link. Its rows
  put the label above the value. The sections are: trigger (time or
  event), commit reminder (the prompt text and the changed files),
  resume (the cause and a link to the stopped turn), app update
  (`agent.toml` applied, apply failed, client updated), code error,
  invalid result, attention, warning and dropped. A source of the kind
  `schedule` is from before triggers: it shows as a quiet "From before
  triggers" section, and not in the pill.
- A turn with only a goal resume shows the plain pill "Resumed · goal
  follow-up". It does not open.
- An app update shows each change as a row with an Added, Changed or
  Removed chip (`items` of the update event). More than 6 rows of one
  kind fold behind "Show N …". An event from before TASK-162 has no
  items and shows its `lines`.
- `turnStart.ts` builds the pill and the sections from the sources.
  The texts are in `TURN_TEXT` in `src/help.ts`.
- The final text of the agent shows as paragraphs. Under it, one
  **steps bar** (`TurnSteps.tsx`) shows the work time, the step count,
  the failed steps, the model and the cost. The bar is closed by
  default.
- Open, the bar shows **groups** and **notes** in time order
  (`stepGroups.ts`). A group is a run of consecutive tool calls of one
  kind, with a friendly name, a count, a status mark and a duration. A
  group shows detail lines only when it has them: the files with their
  added and removed lines, the failed test and its assertion, the
  running command. A click on a group shows its calls with their
  arguments and results. "Open trace" links to the trace.
- A note is a progress text of the agent, a course correction of the
  reviewer, an app reminder or a stale-file note. A note ends the group
  before it. A reminder that repeats shows once, at its last place,
  with its count. The steering text of the reviewer does not show.
- A stopped or failed turn shows a red **stop box** above its steps:
  "Stopped at HH:MM." and one plain sentence (`stopInfo.ts`). The steps
  bar has a Stopped chip. The raw error shows only in the trace.
- A `run_command` result that ends with a non-zero `[exit code: N]` is a
  failed step.
- The durations come from the step times of the transcript (`at` and
  `ended_at` of a part, `docs/api.md`). A turn stored before these
  fields shows no durations.
- While a turn runs, the bar shows a spinner, the current step, the step
  count, the cost so far and Stop.
- A quiet line under the turn shows the agent name and the start and end
  time. The chat shows clock times as 24-hour HH:MM (`chatTime`), and
  ranges as "05:14–05:16". A time on another day also names its day:
  "Mon 09:15" within a week, else "1 Dec 09:15". The pill, the stop box
  and the foot compare with today. The rows of a card compare with the
  start of the turn, and the end of the foot with its start. A range or
  a due row compares the instants, not the clock texts. The inspect
  screens keep the seconds (`clockTime`).
- A message of the operator is a card bubble with "You · time" under
  it. The line names the model only when it is not the agent default.
- The **status** next to Send (`StatusPopover.tsx`) shows the context
  ring with its percentage, and the spend of the agent today against its
  daily budget. A mouse over the button, a focus from the keyboard, a
  click or a tap opens a popover with three sections: Context (with
  `/compact`), Budget and Agent (the model calls and tokens of today,
  with a link to the Report). Budget shows the used part of the agent
  budget and of the installation budget. The used part is the spent
  amount (a solid bar) plus the reservations of the running calls (a
  lighter segment). "Change" opens the definition of the agent for the
  agent budget, and the Budget page of the agent type for its budget. One state
  holds why the popover is open, so that a second click or tap on the
  button closes it. A touch gives no hover. Escape and a tap outside
  close it. The popover is in a portal on the body, above the composer,
  so that no blurred box of the composer becomes its containing block. The numbers come from
  `GET /api/agents/{id}/usage/today`. A turn start or end refreshes
  them, and a poll refreshes them each 60 s.
- The composer is exactly as wide as the chat column. At phone width
  the model chip shortens first, so that the status and Send stay
  whole.

### Pins in the chat

- The **pinned bar** shows one open pin at a time: "Waiting for you",
  its age, "1 of N", the title, Reply and Unpin. The title scrolls to
  the pinned message. When the chat does not show the message, the bar
  shows its text.
- A pinned message has an accent ring, the badge "Pinned · Waiting for
  you", and Reply and Unpin under it.
- Reply puts the composer in reply mode. The reply strip says "Replying
  to pin · title" and has Cancel. "Unpin after sending" is in the
  composer toolbar and is on by default.
- A sent reply has a reply line above its bubble: "Reply to pin" and the
  pin with its title, author and time. It scrolls to the pin. The line
  under the bubble says "pin closed" when the reply closed the pin.

### Composer

The composer is one rounded box: the text on top, the toolbar under it.
The toolbar has "/" (the command palette), the model chip, the context
ring with its percentage, and the round send button.

- Enter sends. Shift+Enter or Alt+Enter starts a new line (TASK-183).
  Ctrl+Enter (Cmd+Enter on a Mac) also sends.
- Enter does not send while an input method (IME) composes a word. An
  IME is the system tool that builds characters from keys, for example
  for Japanese. Enter then picks the word.
- On a touch device with no mouse (`(hover: none) and (pointer: coarse)`),
  Enter starts a new line and the send button sends. An on-screen
  keyboard has no Shift+Enter, and phone chat apps use this rule.
- Enter does nothing when the send button is off.
- The send tooltip and the screen-reader help (`NOTES.chatComposer`,
  `NOTES.chatComposerTouch`) say the rule of the device.

### Code view

The Code view (`src/screens/CodeView.tsx`, TASK-66.13.1) shows the
repository of a code agent, read-only. `src/api/code.ts` holds its routes
and queries (`docs/api.md`, "Repository of a code agent").

- It has three parts: Files, Commits and Uncommitted changes. The route
  keeps the part, the folder, the file and the commit in the URL search
  (`view`, `path`, `file`, `commit`).
- Files has one column (TASK-107), like the repository browser of a code
  host. `Breadcrumbs` show the path. Each folder in the path is a
  button. Below them, the view shows the open folder or the open file,
  never both. It has no folder tree.
- When `file` is set, the folder is the parent of the file, so a link
  with only `file` works. Each step pushes a history entry, so the
  browser back and forward buttons move between folders and files. The
  `Up to <folder>` button closes the file. The file name takes the focus when a
  file opens.
- A file shows with line numbers. A long line scrolls inside the code
  box, not the page.
- Syntax highlighting (TASK-113) uses the core of highlight.js with a
  fixed set of languages: Python, TOML and INI, JSON, YAML, Markdown,
  shell, SQL, TypeScript, JavaScript, CSS and HTML/XML.
  `src/components/code/languages.ts` maps each file extension to a
  language. Other file types stay plain. The UI never guesses a language
  from the content.
- The highlighter is a separate chunk (`highlighter.ts` and
  `syntax.css`). `useHighlight` loads it with a dynamic import when the
  first file opens. Until it loads, the text shows plain. The main
  bundle must never import it.
- A file above 100,000 characters (`HIGHLIGHT_MAX_CHARS`) stays plain.
- The UI never writes highlighter output as HTML. `parseHighlight` reads
  the output into a tree of spans and text, and refuses any other tag.
- The token colours are CSS variables on `.code-source`, with a set for
  each scheme. Each colour has a contrast of at least 4.5:1. They change
  no font size and no line height, so the line numbers stay aligned.
- A symlink shows its target. The view never reads through it: a click
  opens the target path.
- A diff shows each added, removed, hunk and header line with its own
  class (`DiffText`). A commit query never goes stale.
- Above 200 changed files, Uncommitted changes shows the file names and a
  note (`too_many_files`), and no diff.

### Inspect screens of an agent

The Report tab, the trace, the rules and the triggers view use the screen
components in `src/screens/inspect/`. `AgentShell` gives the agent ID to
them through a React context (`InspectAgentScope` in
`src/screens/inspect/common.tsx`). A screen reads it with
`useScopedAgent` or `useAgentFilter` (`scope.ts`). It then shows only the
data of that agent and has no agent filter. The link components
(`InvocationLink`, `RuleLink`, `InspectListLink`) open the routes of the
agent.

## Packaging

Git does not hold the build. The app image builds it (`hagent/Dockerfile`):

1. A Node stage runs `npm ci` and `npm run build` in `frontend/`.
2. The app stage copies `frontend/dist/` to `/opt/hagent/frontend/dist`.
   `/opt/hagent` keeps the layout of the repository, so the default
   `ingress.ui_dir` (empty: `frontend/dist` next to `app/`) finds it.

The app image does not need Node at run time.
