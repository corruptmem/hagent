# hagent management UI

This package is the management UI of hagent (design section 7.2). It is a
React single-page application (SPA) with TanStack Router, TanStack Query
and TanStack Table, built with Vite. `docs/api.md` is the contract with the
app.

## Terms

- **SPA**: a web application that loads one HTML page and changes the
  screen in the browser.
- **Base path**: the URL prefix of the UI. The app serves the UI at `/`
  and adds `<base href="/">` to `index.html`.

## Commands

Run the commands in `components/web/`. `mise run setup` installs the
dependencies with `npm ci`.

| Command          | Effect                                                                         |
| ---------------- | ------------------------------------------------------------------------------ |
| `npm run dev`    | Starts the Vite development server. It forwards `/api` to the app.             |
| `npm run build`  | Checks the types and writes the build to `dist/`.                              |
| `npm run check`  | Runs eslint, prettier, tsc and vitest. `mise run check` runs them in parallel. |
| `npm run format` | Applies the prettier format.                                                   |

## Development with a local app

1. Allow local connections in the app options. Write this file to
   `$HAGENT_DATA_DIR/options.json`:

   ```json
   { "ingress": { "allowed_addresses": ["127.0.0.1", "::1"] } }
   ```

   The default is an empty list, which refuses every request.

2. Start the app: `uv run python -m hagent_app`. See
   `components/hagentd/README.md` for the environment variables.
3. Start the UI: `npm run dev`. The development server forwards `/api` and
   the event WebSocket to `http://127.0.0.1:8099`. Set `HAGENT_APP_URL` to
   use another address.

To test the build with the app, run `npm run build`. The app serves
`components/web/dist` when the `ingress.ui_dir` option is empty.

## Rules

- Use relative URLs only. `src/base.ts` resolves each API path against the
  `<base>` element. Never write a path that starts with `/`.
- Build with `base: "./"` (see `vite.config.ts`), so that each asset URL in
  `index.html` is relative.
- Load data with TanStack Query. The change-event WebSocket
  (`src/events.ts`) reloads the queries. Each topic goes through
  `src/reloader.ts`, which reloads a query at most once each second and never
  cancels a load. A topic must not call `invalidateQueries`: a test fails.
  After the first ready message each query loads once more (TASK-292.41),
  except a query with `meta.ownReload`: the invocation log and its summary.
  Its screen reloads such a query. A change during its first load reloads it
  once after that load.
- The query defaults are in `src/queryDefaults.ts` (TASK-185). A query
  stays fresh for 10 seconds, so a screen that opens again sends no
  request. The cache keeps the data of a closed screen for 30 minutes, so
  the screen opens with that data at once and loads again in the
  background. The change events and a reconnect of the socket mark the
  queries stale, so the cache never hides a change. A screen shows
  "Loading" only when the cache has no data for it. A query does
  not retry a 4xx answer (except 408 and 429), because a retry gives the
  same answer.
- `src/lazyScreens.ts` loads each screen that is not on the first view as
  its own chunk: the trace, Settings, System health and
  a skill. The router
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
  loads them again. The chat picks its view by the harness. It uses
  `useAgentHarness`, so it shows its view before the agent request ends.
- **Harnesses** (TASK-208.3, design section 6.3). `GET api/harnesses`
  gives the descriptor of each harness. A shared component asks the
  descriptor (`src/harnesses/descriptors.ts`): a feature (`hasFeature`) or a
  definition field (`showsField`). It never compares the
  kind of an agent with a kind name. Only the components in the folder of
  one harness (`src/harnesses/<kind>/`) know their kind.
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
  wraps below it on a phone. The machine harness puts the brief
  guide (`BriefGuide`) there. Its field "Brief" is optional.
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
- The definition view (`src/screens/definition/`) is read-only. The
  panels of the harness change the definition (see "Chat of a machine
  agent").
- Each row of the definition view has a `data-path` attribute: the path of
  its `DEFINITION_FIELDS` entry. A test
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
- A new definition field or setting needs an entry in `src/help.ts`. Show it
  with `HelpText`, and give the control `aria-describedby={helpId(path)}`.
- An explanation (`Explain`) and a toggletip (`Toggletip`) are a button
  named "About <name>" and a status region. The text opens below the
  button with a fixed position, so a scroll container does not cut it.
- Never show an API key. The settings API returns only a hint. The key
  field is a password field, and it is empty again after a save.
- The inspect screens never show an API key or the link secret. The app
  replaces old approval action IDs before it sends a trace.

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
- The /outputs panel of a machine agent shows each output with its value.
  The history chart (`src/screens/outputs/ValueChart.tsx`, TASK-111) is an
  inline SVG with no chart library. A numeric output (from its spec:
  `isNumeric`) gets the chart; every output gets the list of writes.
- TASK-271: the same panel lists the managed inputs below the outputs of
  their device (`inputsOn`, `inputText`). A row is a status: the value, the
  time and the person of the last change. It has no control, because a person
  changes an input in HA. The event topic `inputs` refetches the outputs key.
- TASK-272: `src/screens/outputs/values.ts` makes the short text of each
  entity kind, and `EntityMore` shows the rest below the row: the facts of a
  climate, fan or light entity, the to-do items, the picture and the position. The
  current value comes from `value` of the output, because a write in the
  history holds only a reduced form for some kinds. A value of a wrong form
  shows as "unknown", never as JSON. A password shows only "hidden" or "not
  set". The coordinates of a tracker are in the page only after a press.
- TASK-275: a light that is on shows a swatch of its colour, the colour
  temperature and the effect. `lightColor` makes the colour of the swatch from
  checked numbers only, so no text of an agent gets into a style.
- TASK-245: the card "Entities the agent changed" (`ChangedEntities`) is
  in the /outputs panel of a machine agent. It reads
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
- TASK-241.5: below the cards, the /outputs panel has a "Limits" section.
  It edits `guardrails.max_output_changes` with `useFieldDraft` and shows
  `guardrails.max_outputs` (with the count of managed outputs and inputs),
  `guardrails.output_keys` and `guardrails.output_platforms` read-only.

### Markdown and maths

- `src/components/Markdown.tsx` is the one Markdown renderer. It renders
  agent replies. It builds React
  elements only (except KaTeX output, see below), so raw HTML shows as
  text. A link opens only an
  `http:`, `https:` or `mailto:` address.
  Each inline token looks at most 500 characters ahead on one line,
  quotes and lists nest at most 10 levels, and a text over 64 KiB shows
  as plain text. Each text can render up to 4,096 table cells, including
  the empty cells that fill short rows. A table that exceeds the cells
  left shows its source as plain text. The same limit applies when a
  draft grows. The parse is memoised, and an error boundary shows plain
  text when a render fails.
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

## Defaults and reset

A setting with no stored value uses its default. `GET api/settings` gives
the stored values in `settings` and the defaults in `defaults`. A field
shows the value in use. When the stored value differs from the default,
the field shows "Revert to default". A revert stores `null`: the setting
then follows its default, also after an app update changes it.

"Reset all settings" loads a preview from the API and lists each change
before the person confirms. "Reset all settings" keeps the API keys
unless the person selects them.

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
agent type shows a page when it has a setting of the page. When the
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
- `Skills.tsx` shows the finder of skills, then the skills of the library
  and the installed skills with a switch for new agents. The finder is
  `SkillFinder` (`src/components/skills/`), for each screen that installs
  skills. With the prop `agent`, it adds skills to one agent
  (`SkillsPanel` of a machine agent, TASK-210.29). It shows a skill with
  `SkillReview` before Install. The text of a
  skill is hostile: show it with `visible` or `nameText`, never as Markdown.

`Programs.tsx` (General > Connected programs, TASK-274) shows the programs outside
hagent that a person gave access: a status list, not a form. The app gives the
value of a token one time. `TokenDialog` keeps it only while the dialog is open,
and only "Done" closes that step. The name of a program is text that nobody
checked: show it with `nameText` in a `bdi` element.

`Maintenance.tsx` (General > Maintenance, TASK-288) plans a stop of all agents and shows
each agent with its note. `MaintenanceBar` in `ShellBars.tsx` shows a planned stop and the
maintenance mode on each page, with the button to cancel or to end it. The countdown starts
at `now` of the answer, because the clock of the device can be wrong. A note is text of an
agent: show it with `nameText`.

An API key shows in masked form with its source. Replace opens an empty
input. Remove shows only for a key that the settings hold, and it asks for
a confirmation.

Some general settings have no field: the prompt cache overrides, the
OpenRouter routing of Claude models and the output limits. They stay settings of the API and of the `providers`
section of `options.json`.
`SETTINGS_WITHOUT_UI` in `src/test/settings.ts` lists them for the tests.

## Look and theme

The UI has its own design system (TASK-73). It does not copy the look of
the HA frontend.

### Terms

- **Design token**: a CSS custom property that holds one design value, for
  example a colour or a spacing step.
- **Scheme**: light or dark.

### Files

| File                   | Content                                                                                                                   |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| `src/theme/fonts.css`  | The faces of the bundled fonts (see the paragraph on fonts above).                                                        |
| `src/theme/tokens.css` | The design tokens (`--hg-*`): literal values for the light scheme (`:root`) and the dark scheme (`[data-scheme="dark"]`). |
| `src/theme/scheme.ts`  | Selects the scheme. `main.tsx` calls `startTheme(window)` before the first render.                                        |
| `src/styles.css`       | The component styles. They take colour, type, spacing, radius, elevation and motion only from `--hg-*` tokens.            |
| `src/theme/motion.css` | The motion: hover and press feedback and the enter animations (see "Motion"). It loads after `styles.css`.                |
| `src/theme/motion.ts`  | The screen fade after a change of the path.                                                                               |
| `src/components/ui/`   | The shared components. Import them from `src/components/ui` (`index.ts`).                                                 |
| `harness/`             | The screenshot harness: the UI against a fake API with synthetic data (see `harness/README.md`).                          |

### Scheme

1. `prefers-color-scheme` (the system setting of the browser) selects the
   scheme. `scheme.ts` sets it as `data-scheme` and follows a change.
2. The **theme setting** (TASK-161) is Light, Dark or System. General >
   Appearance shows it. The browser keeps it in `localStorage` (`hagent.theme`), so
   each browser has its own setting. Light and Dark fix the scheme.
   System follows step 1. A blocked storage keeps the setting for the page
   only.

The **logo** is the `Logo` component: a white house with two eyes on
violet, in the same colours in both schemes. `public/favicon.svg` is the
same drawing for the browser tab. Change both together.

The UI bundles two variable fonts from the npm packages
`@fontsource-variable/inter` and `@fontsource-variable/jetbrains-mono`
(TASK-162). `src/theme/fonts.css` declares their faces, copied from the
packages with one change (see below). The CSS files of the packages are
not imported. Vite copies the font files into the build. Each font file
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

A new text colour needs a contrast of 4.5:1 or more with its background. A
control, a chart bar and the focus ring need 3:1 (WCAG 2.2 AA). Check both
schemes.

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
- The content of an open `details` element fades in. The close is
  immediate.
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
- The agent drop-down shows each agent with its kind, its mode (Off or
  Live) and its cost today. It also links to the agent list
  and to New agent.
- The introduction of a screen (`Intro`) shows two lines and a "More"
  button. The whole text stays in the document for a screen reader.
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

| Path                              | Screen                    | Content                                                                                                                                                                                                                              |
| --------------------------------- | ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `agents`                          | `AgentsList`              | The agents and the open pins. Create, copy, turn on or off, delete.                                                                                                                                                                  |
| `agents/new`, `agents/new/<kind>` | `NewAgentScreen`          | The creation screen of a harness. `agents/new` opens the one of the default harness.                                                                                                                                                 |
| `agents/<id>`                     | (redirect)                | Opens the chat of the agent.                                                                                                                                                                                                         |
| `agents/<id>/chat`                | `Chat`                    | The chat with the agent (see "Chat screen" and "Slash commands"). `?view=<name>` opens a slash-command view.                                                                                                                         |
| `agents/<id>/code`, `versions`    | (redirect)                | Opens the chat with the Versions panel.                                                                                                                                                                                              |
| `agents/<id>/report`              | (redirect)                | Opens the chat with the Report panel, or the trace page with `?trace=<id>`.                                                                                                                                                          |
| `agents/<id>/invocations/<id>`    | `Trace`                   | One invocation: inputs, each tool call with its scope decision, the inbox item, the result and the cost.                                                                                                                             |
| `rooms/<id>`                      | `Room`                    | A room: a conversation of agents and people (see "Rooms").                                                                                                                                                                           |
| `skills`, `skills/<id>`           | `SkillsList`, `SkillView` | The skills.                                                                                                                                                                                                                          |
| `health`                          | `Health`                  | The System health page (TASK-231.1): the responsiveness (live, each second), the memory of the host, the database, the card of each harness (`health` in `src/harnesses/registry.ts`, for example the machine disks) and the stalls. |
| `settings/<scope>/<page>`         | `Settings`                | The settings: General (Appearance, Providers, GitHub, Connected programs, Pricing, Notifications, System, Maintenance, History, Account) and the pages of each agent type. See "Settings pages".                                     |

The routes of the removed tabs (TASK-161) redirect:

| Old route                                                                             | New place               |
| ------------------------------------------------------------------------------------- | ----------------------- |
| `agents/<id>/outputs`, `changes`                                                      | `chat?view=outputs`     |
| `agents/<id>/schedules`, `triggers`                                                   | `chat?view=triggers`    |
| `agents/<id>/permissions`                                                             | `chat?view=permissions` |
| `agents/<id>/definition`                                                              | `chat?view=definition`  |
| `agents/<id>/invocations`, `cost`                                                     | `chat?view=report`      |
| `agents/<id>/goal`, `workspace`, `test`, `requests`, `approvals`, `pipeline`, `rules` | `chat`                  |
| `inspect`, `inspect/...`                                                              | `agents`                |

### Slash commands

A **slash command** is a command that the operator types in the chat
composer after "/" (TASK-161). A command never goes to the agent.

- Type "/" to open the palette. The arrow keys move, Enter or Tab runs,
  Escape clears.
- A **view** command opens a panel. The route keeps the panel in `?view=`.
- An **action** command runs at once or asks first. One status line shows
  the result.

### Chat of a machine agent

A harness can give its own chat view (`chatView` in
`src/harnesses/registry.ts`). That view owns the layout of the chat page. The
machine agent has one (`src/harnesses/machine/`, TASK-210.22).

- A **panel** is a view next to the chat. `panels/registry.ts` is the one
  list of the panels. The slash list, the command links, the head of the
  panel and the empty state read it. To give a panel its content, set
  `content` of its entry. A panel with no content shows its `empty` text.
- The open panel is in the address (`?view=`). `aliases` of an entry keeps
  the older names, for example `?view=definition` opens `/history`.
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
- At phone width all composer controls stay on one row. A choice has its
  label in small text above its value, and no arrow (TASK-297). The options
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
- The links that the agent made (`HeaderLinks.tsx`) stand beside the agent drop-down
  (`agentBar` in the registry), and never among the controls of hagent at the right.
- The chat follows a new entry or more draft text only while the view is at
  the bottom (48 px slack, `END_SLACK` in `src/screens/chat/scroll.ts`). While the operator reads older entries,
  the view stays put and the jump button (`chat-jump`) shows "N new
  messages": the message entries below the newest entry that the operator
  saw at the bottom. A step, a remark, a request, a wake line and more draft
  text do not count. With no new message the button says "Jump to latest". A status
  region announces the count. A send always goes to the bottom (TASK-249).
- In tests, `layout.machine` (`src/test/layout.ts`) gives the machine chat
  list a content height, because the list is not virtual.
- A message of a connected program (role `program`, TASK-274) is a row of its own,
  on the side of the agent. It names the program and the person who connected it
  (`ProgramName`), and never says "You". Its text shows as plain text. The inbox
  panel shows the same names, and leaves out the line that the app writes before
  the text for the agent.
- A press that was meant for something else must not decide (TASK-292.16).
  `SettledButton` takes a press only when the button stayed at its place for
  500 ms. Use it for an action that the operator must mean: Approve, Undo,
  Revert and Delete of a version. The chat does not follow a new entry while
  the pointer or a finger is on a card with `data-hold` (`useHeldCard`). The
  tests set the time to 0 (`src/test/setup.ts`).
- The send of the chat empties the box at its start. A failure puts the text
  back, above text typed since. Each message has an ID (`sendId.ts`), and a
  send again of the same message keeps it. The browser keeps the draft
  (`chatDraft.ts`) and the composer options (`chatOptions.ts`) for each agent.
- An open request with no loaded entry shows above the messages
  (`OlderRequests.tsx`).
- **The work of a turn** (TASK-323, `turnView` in `entries.ts`): a **remark** is a message
  with `interim: true`. While the turn runs, its row shows the messages, the newest
  remark and the step that runs now. After the turn, one button holds all remarks and
  steps in their order (`Work` in `ChatBlock.tsx`). A message, a card, a picture or a cut
  text never goes into it. The fold has one key for the life of the row, so it stays
  open during an update. "9+ steps" means that older entries are not loaded. A turn that
  goes on in a later row has one fold in each row, and only the last one has the time.
- Nobody knows at the start of a draft if it is a remark or the answer. So a short
  draft has the colour of a remark and the size of a message (`is-open`). An answer
  changes only its colour when it is final, has more than 160 characters or has a form
  (a list, a table, code, a second paragraph). No word of it moves. A remark becomes
  smaller one time, at the same place.
- A remark is no new message: the jump button and its status region do not count it.
- **The working line** (TASK-307, `WorkingLine.tsx`) is the last row while the agent has a
  message: a mark, a text and the time since the message came. `progressOf` joins the
  entries with `hold` of `GET .../machine/problems`, because an item stays `leased` after
  a crash. The chat asks for it each 10 s, only while the agent has or gets a message. A
  hidden status region has the text with no time, so a screen reader hears each state
  once.
- **The stop** (`StopButton.tsx`) takes the place of the send button while a turn runs, the
  box has no text and no file, and no send is on its way. Enter never stops a turn. It is a
  `SettledButton`, so the second tap of a double tap on Send stops nothing. An error shows
  at the box.
- `entries.ts` groups the entries into rows. The time and the cost of a turn
  come from the app records (`turn`), never from the agent.
- The screen has no tab strip (TASK-231.10). `/versions` shows the versions with Revert, Export and Delete. `/report` shows
  the totals, the cost of each day and the runs. A run opens its trace page.

### Agent panels (TASK-270.3)

A panel is an interactive part of a chat message. A2UI describes the parts
as data. The **catalog** defines the parts and functions that hagent accepts.
See [Chat panels](../../docs/design-machine.md#chat-panels-task-2702) for
the message format. Keep the summary outside the renderer so that a page
can show it even if it cannot load or understand the panel.

To add a part, work in `src/components/a2ui/`.

1. Define the schema in `definitions.ts` and register it in `components`.
   Run `node harness/panel-catalog.mjs` from `components/web`. Commit the
   catalog and common types that this command writes for the app.
   `npm run typecheck` checks that the generated files match the source.
2. In `machine/panels.py`, classify the part as display or input.
   The app checks the schema. Add rules for resolved values there. Include each use in the size limits.
   Mirror those limits in `safety.ts` before the browser starts A2UI.
3. Implement the React part in `catalog.tsx` and register it in the catalog.
   Use the examples in `src/test/fixtures/panels.json` for both checks.

Keep old catalog IDs and their meanings when you introduce an incompatible
format. Load all runtime imports through `a2uiRuntime.tsx`. A data refresh
changes the data model of the existing view. Only a new panel revision
resets the controls.

### History and restore (TASK-293.6)

`src/history/` compares two states: of a definition
(`definitionChanges.ts`) and of the settings (`settingsChanges.ts`). Each
gives the permissions that a change gives and takes, and each field that
differs. The panel `/history` of a machine agent and General > History use
them. `RestoreDialog` is the one confirmation of a restore: it names each
permission that comes back, and it asks again when the state of now
changed. A new definition field counts as a permission until
`definitionChanges.ts` names it as none. Add its words to `PERMISSION_TEXT`
in `src/help.ts`.

### Allow a refused host (TASK-293.8)

A web request of a host that the list did not have has the action "Allow" in
`/report` (`harnesses/machine/WebRequests.tsx`). `allowlist.ts` says which
record can have it. `AllowHost.tsx` asks first, and saves `host:port` with
`changeDefinition`.

### The unread count outside the page (TASK-293.22)

`screens/useUnreadCount.ts` puts the number of unread chats and rooms in the
tab title, and on the icon of the installed app where the browser supports
it. `Shell` calls it, so it reads the two queries of the list of chats on
each screen. The count of rooms covers the pages of the list that the page
loaded.

### Rooms

A room is a conversation of agents and people (TASK-268.3, design section 7.8).
It is beside the agents, not in the chat of one agent. The code is in
`src/screens/rooms/`, and `src/api/rooms.ts` has the queries.

- On a phone, the rooms are in the list of chats. On a wide window they are an own
  list above the agents table. `RoomRow` is the row of both.
- The list loads 50 rooms per page. The room screen reads one room by ID.
  The members dialog lets a person delete the room after confirmation.
- `usePlace` keeps the place. At the end, the list follows a new message. Else the
  first message in view does not move, also when an older page comes above it.
- A new message loads only the messages after the newest one (`newMessagesQuery`).
  The room (`last_message`) says that there is one. A reconnect loads
  each loaded page again.
- The mentions that wait have an own query (`mentionsQuery`), one for each 100
  messages. The events `invocations` `finished` and `machine_chat` (`acked`, `ended`, `failed`,
  `removed`) load it again. The app sends no `rooms` event for this state.
- Each agent reads each message, unless a person sets it to "Only when tagged" in
  the members dialog, or its program is older (`can_hear` is false). A tag asks the
  agent for a response (TASK-276).
- A tag is the exception, so the box looks like a normal chat box. The person types
  "@" or presses the @ button next to Send. The composer shows the list of names
  (`tags` of `ChatComposer`): "All" first, and an agent that is off as "off".
  `tags.ts` finds the names in the text. The UI sends the IDs and never
  `mention_all`: an agent that joins at that moment gets no tag.
- `TagChips` shows a chip for each tagged agent above the text. A press removes the
  tag. The box has a sentence only when a message with no tag reaches nobody: the
  room is paused, it has no agent, each agent is off, or no agent reads each message.
- `Reactions.tsx` has the chips below a message and the picker. `emoji.ts` checks
  that a text is one emoji. Show the emoji of a reaction with `emojiText`: another
  text then shows its hidden characters.
- The event `rooms` `reaction` loads only its message (`reloadReactions`).
- `Activity` names the agents that read now and the ones that wait.
- The fields `reactions`, `hears`, `can_hear`, `activity` and `quiet` are optional.
  An app from before TASK-276 does not send them, and the page then hides their parts.
- The name of a room, of an agent and of a person is text that nobody checked. Show
  it with `nameText`, or with `agentName` and `senderName` of `names.ts`.
- `MENTION_REASONS` in `src/help.ts` has the words for each code. An unknown code
  shows as it is.

### Composer

The composer is one rounded box: the text on top, the toolbar under it.
The toolbar has "/" (the command palette), the options of the harness and
the send button. In the chat of a machine agent, the stop button takes its place
while a turn runs and the box is empty.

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

### Inspect screens of an agent

The report panel and the trace use the screen components in
`src/screens/inspect/`. `AgentShell` gives the agent ID to them through a
React context (`InspectAgentScope` in `src/screens/inspect/common.tsx`). A
screen reads it with `useScopedAgent` (`scope.ts`). It then shows only the
data of that agent and has no agent filter.

## Installed web app (TASK-267.3)

| File                          | Content                                                                              |
| ----------------------------- | ------------------------------------------------------------------------------------ |
| `public/manifest.webmanifest` | The name, the icons and the start page of the installed app.                         |
| `public/icons/`               | The icons. `harness/icons.mjs` draws them from `public/favicon.svg`.                 |
| `public/sw.js`                | The service worker: the script that the browser runs between a page and the network. |
| `src/worker.ts`               | Registers the service worker. Only a production build does this.                     |
| `src/push.ts`                 | The Web Push subscription of the browser, and the tap on a notice (TASK-267.4).      |
| `src/version.ts`              | Reloads an open page after an upgrade.                                               |
| `src/connection.ts`           | Whether the page has contact with the app.                                           |
| `src/screens/ShellBars.tsx`   | The bars: no connection, and a new version.                                          |

Rules:

- The service worker has no cache. Do not add one: the app must not show old
  data or an old login page. It handles page loads only, and no path below
  `api/`.
- The worker shows a notice for each push, also for one that it cannot read.
  Safari takes the permission away after a push with no notice.
- Ask for the permission only in a tap, and call `subscribe` directly in it.
  Safari refuses a call that comes after another request.
- The worker sends the request of a page as it is. A changed request loses the
  way to the login page.
- To remove the worker, ship a `sw.js` that unregisters itself, and remove the
  call of `registerWorker` in `src/main.tsx`. A missing `sw.js` removes nothing.
- With an ended session, the browser cannot get a new `sw.js`. The person must
  sign in first.
- Each query and mutation has `networkMode: "always"`. With no network, a request
  fails and the screen says so.
- Use `--hg-safe-top`, `--hg-safe-right`, `--hg-safe-bottom` and
  `--hg-safe-left` for a box at an edge of the window. They hold the room for the
  camera and the home line of a phone.
- `useReadMark` tells the app that the person read a chat or a room. It does
  this only while the page is visible, the chat is at its end, and no panel or
  dialog covers it.

## Packaging

Git does not hold the build. The app image builds it (`deploy/standalone/Dockerfile`):

1. A Node stage runs `npm ci` and `npm run build` in `components/web/`.
2. The app stage copies `components/web/dist/` to
   `/opt/hagent/components/web/dist`. `/opt/hagent` keeps the layout of the
   repository, so the default `ingress.ui_dir` (empty: `components/web/dist`
   next to `components/hagentd/`) finds it.

The app image does not need Node at run time.
