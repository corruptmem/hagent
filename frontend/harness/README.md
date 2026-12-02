# Screenshot harness

The harness runs the real management UI against a fake management API in
the browser (TASK-73). It needs no app, no HA instance and no provider.
Use it to look at every screen with realistic data, and to capture
screenshots before and after a UI change.

## Terms

- **Seed data**: the synthetic data of the fake API, in `seed/`. It names
  no real person or home.
- **Fake API**: `fakeApi.ts`. It answers each GET route of `docs/api.md`
  from the seed data, and each write with an empty success.

## Files

| File             | Content                                                                                                     |
| ---------------- | ----------------------------------------------------------------------------------------------------------- |
| `index.html`     | The page of the harness.                                                                                    |
| `main.ts`        | Replaces `fetch` with the fake API and `WebSocket` with a quiet socket, then loads `src/main.tsx`.          |
| `fakeApi.ts`     | The routes of the fake API.                                                                                 |
| `seed/`          | Six agents (two code agents), chat timelines, code-agent transcripts, a repository, invocations, cost, etc. |
| `vite.config.ts` | The Vite server of the harness (port 5199).                                                                 |
| `shots.mjs`      | Takes a full-page screenshot of each screen with Playwright.                                                |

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

`shots.mjs` writes `report.json` with the sideways overflow of each
screen, and prints each route that the fake API does not know. At 720 px
or less it also writes two lists for each screen (TASK-106):

- `small`: each visible control with a **touch target** under 44 by
  44 px. The touch target is the box of the control, grown by its
  absolute `::after` box. A link in running text, a link in an invocation
  row (the row takes the tap) and a bar of the activity chart are exempt.
- `cut`: each element that ends right of the window outside a box that
  scrolls or clips sideways.

The script prints each screen with an overflow, a small target or a cut
element. A full-page screenshot shows the fixed bottom navigation bar at
the bottom of the first window height, not at the end of the page. Add a new
route to `fakeApi.ts` when a new screen needs one.
