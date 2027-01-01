# Screenshot harness

The harness runs the real management UI against a fake management API in
the browser (TASK-73). It needs no app, no HA instance and no provider.
Use it to look at every screen with realistic data, and to capture
screenshots before and after a UI change.

## Terms

- **Seed data**: the synthetic data of the fake API, in `seed/`. It names
  no real person or home.
- **Fake API**: `fakeApi.ts`. It answers each GET route of `docs/api.md`
  from the seed data, and each write with an empty success. A save of the
  machine agent changes the seed data in the page.

## Files

| File             | Content                                                                                            |
| ---------------- | -------------------------------------------------------------------------------------------------- |
| `index.html`     | The page of the harness.                                                                           |
| `main.ts`        | Replaces `fetch` with the fake API and `WebSocket` with a quiet socket, then loads `src/main.tsx`. |
| `fakeApi.ts`     | The routes of the fake API.                                                                        |
| `seed/`          | Seven machine agents, a machine chat, rooms, invocations, cost, etc.                               |
| `vite.config.ts` | The Vite server of the harness (port 5199).                                                        |
| `icons.mjs`      | Draws the icons of the installed web app from `public/favicon.svg`.                                |
| `shots.mjs`      | Takes a full-page screenshot of each screen with Playwright.                                       |

The seed data uses the types of `src/api/types.ts`, so `npm run typecheck`
finds a seed that no longer matches the API.

## Use

1. Start the harness: `npm run harness`. Open `http://127.0.0.1:5199/`.
2. Install `playwright-core` outside the repository, for example in a
   scratch folder: `npm i playwright-core`. The harness uses the installed
   Chrome (`/usr/bin/google-chrome`, or set `CHROME`).
3. Take the screenshots:

   ```sh
   PW_CORE=<scratch>/node_modules/playwright-core \
     node harness/shots.mjs <out dir> [filter] [widths] [schemes]
   ```

   The defaults are all screens, 360, 390, 430 and 1440 px, light and
   dark. The
   browser clock stops at 2026-11-30 12:00 UTC, so each run gives the same
   relative times.

Add `?latency=MS` to the address to delay each answer of the fake API by
MS milliseconds, as the HA cloud proxy does. With a latency, the console
logs each request with its start and end time. Use it to measure the time
to the first content of a screen.

The skills of the machine agent change on the page until a reload
(TASK-210.29). Add `?fault=no-skills` for a machine agent with no skills.

The System health page shows the Machine disks card with no problem. Add
`?fault=pool` for one problem of the machine pool (TASK-231.9).

Add `?fault=config-files` for a machine chat with changes of the config files
of Home Assistant (TASK-300).

Add `?fault=planned`, `stopping`, `maintenance` or `maintenance-last` for a planned
stop of all agents, for the maintenance mode and for the record of the last stop
(TASK-288).

Add `?fault=push-on`, `push-off`, `push-blocked`, `push-install` or
`push-login-off` for the states of the card "This device" on Settings >
Notifications (TASK-267.4). `push.ts` fakes the browser.

Add `?fault=programs-off` for Settings > Connected programs with the login off
(TASK-274).

Add `?fault=offline` for a page that lost the app (TASK-267.3).

Add `?empty=1` to the address for an empty agents list (TASK-231.2).

Add `?fault=limits` for the requests for a larger machine and for the memory kills
(TASK-301).

Add `?fault=automations` for the requests about automations of HA
(TASK-290): the rights, a change, a change that waits for HA, and a change with no question.

Add `?fault=named-inboxes` for an agent with more than one inbox
(TASK-266.3): the `/inbox` panel, and the two problems of an inbox.

Add `?fault=hold-queued`, `hold-budget`, `hold-model` or `hold-lost` for what the
agent does with its message (TASK-307).

Add `?fault=links` for the links of an agent in the top bar, or `links-many` for the
most links with a long name of the agent (TASK-307).

Add `?fault=start` for an agent that does not start (TASK-293.19): the
notice in the chat has the last lines of its log.

Add `?fault=unavailable` for an unavailable machine harness (TASK-210.10).
The Settings pages of machine agents then show the reason and "Check
again". The check answers `restart_needed`.

Add `?fault=no-key` for a model catalogue in which the provider of
`vendor/model-mini` has no API key (TASK-229). The chat model picker and
the machine chat model panel then show that model as "No key".

Add `?fault=cap-full` for a machine agent whose kept versions fill the
version disk cap: the `/versions` panel names the cause (TASK-237).

`shots.mjs` writes `report.json` with the sideways overflow of each
screen, and prints each route that the fake API does not know. Add a new
route to `fakeApi.ts` when a new screen needs one. At 720 px
or less it also writes three lists for each screen (TASK-106):

- `small`: each visible control with a **touch target** under 44 by
  44 px. The touch target is the box of the control, grown by its
  absolute `::after` box.
- `taps`: each control whose real tap area is under 44 by 44 px. The
  script taps each point on the lines through the centre of the control,
  sideways and up and down, and counts the points that reach it. This
  finds a target that a box clips or that a neighbour covers, and names
  the neighbour. The tap test runs in the first colour scheme only.
- `cut`: each element that ends right of the window outside a box that
  scrolls or clips sideways.

Exempt: a link or an About button in running text, a link in an
invocation row (the row takes the tap), a bar of the activity chart, a
control in a closed section, a control under an open sheet or dialog and
a control of the chat (a virtual list renders other rows after a scroll).

Each screen at phone width has a second entry, "(open)": the same checks
with each closed section open. The script prints each entry with an
overflow, a small target, a missed tap or a cut element. A full run takes
about 15 minutes.

A full-page screenshot shows the fixed bottom navigation bar at the
bottom of the first window height, not at the end of the page.
