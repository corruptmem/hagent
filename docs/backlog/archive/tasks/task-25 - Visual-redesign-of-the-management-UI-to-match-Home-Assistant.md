---
id: TASK-25
title: Visual redesign of the management UI to match Home Assistant
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-21 21:01'
updated_date: '2026-11-30 00:10'
labels:
  - frontend
dependencies: []
references:
  - frontend/src/styles.css
  - frontend/src/screens
  - frontend/src/components
priority: medium
type: feature
ordinal: 25000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The management UI works, but its look is basic: about 440 lines of plain CSS, no shared components and simple light and dark support. Nobody has checked it in a real browser yet. Only jsdom tests and the container smoke test cover it.

The UI opens inside HA through Ingress, so it should look like a part of HA. This task gives all screens a consistent look that matches the HA frontend (typography, cards, spacing, colours, controls) and follows the active HA theme and dark mode. The task changes the look and the layout. It does not change features or the management API.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 All screens (agents, agent editor, versions, test panel, inspect screens, knowledge, settings) use one shared set of components and design tokens for colour, type, spacing, radius and elevation
- [x] #2 The look matches the HA frontend: cards, buttons, inputs, tables, tabs, dialogs, status chips and empty states look like their HA counterparts
- [ ] #3 Inside HA, the UI follows the active HA theme, including a custom theme and its dark mode; outside HA, or if it cannot read the theme, it uses the HA default light or dark theme from the system setting
- [x] #4 Every screen works at phone width (the HA Companion app) and at desktop width, with no horizontal page scroll
- [x] #5 Loading, error, empty and saving states have a consistent look on every screen
- [x] #6 Text and controls meet WCAG 2.2 AA contrast in light and dark mode; all controls work with the keyboard and show a visible focus
- [ ] #7 Each screen is checked in a real browser through Ingress, at phone and desktop width, in light and dark mode; the task notes record the result
- [x] #8 Existing frontend tests pass; tests cover the theme fallback; the smoke test (`mise run smoke-app`) passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add src/theme/tokens.css: the HA default light and dark palette (HA frontend color.globals.ts, core.globals.ts) under the HA variable names, plus hagent tokens (--hg-*) for colour, type, spacing, radius and elevation. The hagent tokens read the HA variables.
2. Add src/theme/haTheme.ts: read the computed HA variables of the parent document (same origin under Ingress) and copy them to the UI root. Detect dark mode from the luminance of --primary-background-color. Watch the parent root style with a MutationObserver. If the parent is not reachable (no parent, cross-origin error, no HA variables), set data-scheme from prefers-color-scheme and follow its changes.
3. Add vitest tests for the fallback path and the parent-theme path with a fake parent document, and a contrast test for the default token pairs (WCAG 2.2 AA).
4. Add shared components in src/components/ui/: PageHeader, Card, Tabs, StatusChip, EmptyState, Loading, Dialog, TableWrap. Rewrite styles.css as the component layer on the tokens only.
5. Move every screen to the shared components: loading, error, empty and saving states, tables in a scroll wrapper, confirm boxes as dialogs.
6. Make the shell responsive: side navigation at desktop width, top bar with scrollable navigation at phone width. No horizontal page scroll.
7. Visible focus ring and keyboard access for all controls.
8. Run the Vite dev server against a fake API, take headless Chrome screenshots of each screen at 390 px and 1280 px, light and dark. Fix the faults.
9. Update frontend/README.md (tokens, components, theme). Run mise run check and mise run smoke-app.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Theme research (HA frontend source, dev branch, 2026-11): applyThemesOnElement() writes a custom theme and dark mode as inline style on the root element of the HA document. The HA stylesheets hold the default light theme. So the bridge reads getComputedStyle(parent root), not the inline style. Default primary is now #009ac7 (core.globals.ts), not #03a9f4.

Decisions:
- tokens.css layer 1 = HA variable names with the HA default light and dark values. Layer 2 = --hg-* tokens. Components use only layer 2.
- data-scheme drives every dark token, not a media query. The bridge sets it from the luminance of the parent --primary-background-color, or from prefers-color-scheme in the fallback.
- AC #6 conflicts with the HA defaults: #009ac7 with white text is about 3.1:1, #db4437 on white is about 4.3:1, divider borders are below 3:1. Text, link, chip and filled-button tokens mix the theme colour with black (light) or white (dark). Control borders mix text and card 50/50 (3:1 or more). These tokens still follow a custom theme colour. A custom theme can still fail contrast. The UI cannot correct that.
- Confirm boxes are now modal dialogs (Dialog): focus moves in, Tab stays inside, Escape closes, focus returns. Phone width shows them as a bottom sheet.
- Lists show no empty table on error (isError branch).
- No new npm dependencies.

Real-browser check (AC #7, not through Ingress): Vite dev server with a fake API. The fake API serves the responses that the vitest suite records from src/test fixtures. Headless Chrome (Playwright, channel chrome) took 20 screens x 390/1280 px x light/dark = 80 screenshots. Each screenshot run checks: horizontal page overflow (scrollWidth - innerWidth), and axe-core 4.10.3 rules color-contrast, button-name, label, link-name, nested-interactive, scrollable-region-focusable. Final run: 80 shots, 0 findings. Faults found and fixed on the way: knowledge table in the agent editor overflowed 7 px at 390 px; scrollable tables and code blocks had no keyboard access; td.actions was display:inline-flex; toolbars inside cards had the page colour; lists showed an empty table under an error.
- Keyboard: Tab order through navigation, header action and table controls shows a 2 px solid focus ring in light and dark. The delete dialog takes focus on Cancel, Escape closes it, focus returns to Delete.
- Parent-theme path in a real browser: a same-origin page with a custom theme as inline style on its root holds the UI in an iframe. The UI reports data-theme-source=ha, copies --primary-color, and selects light or dark from the background. A change of the parent root style switches the UI to dark at once.
- Loading (held API request) and error (HTTP 500) states: screenshots at both widths and schemes.
- Production build (vite build) served as static files: CSS and fallback theme work, no overflow.
- Open: the check through HA Ingress in the real HA, and the live part of AC #3 (custom HA theme and its dark mode in the real HA frontend). This task must not touch the live HA.

Validation: mise run check passed after the merge of impl2 (ruff, mypy, pytest 1123 passed, integration tests, frontend 106 tests including 44 theme and contrast tests). mise run smoke-app passed (UI index 200, clean stop, no ERROR lines). AC #2 is checked from screenshots against the HA frontend source values (palette, card radius and border, pill buttons, tabs, alerts, chips, dialogs); a side-by-side check with the live HA frontend is part of the open AC #7. AC #6 holds for the HA default light and dark themes. AC #3 stays open: the fake-parent tests (vitest) and the real-browser fake-parent check pass, but the live HA theme check needs the real HA.

Second pass after review:
- Fixed: the upload and replace file inputs used the hidden attribute, so the keyboard could not reach them. They now use a visually hidden class. The label button shows the focus ring through :focus-within.
- Card now holds the trace and permission panels. fieldset and .panel keep the same card look.
- Keyboard check on all 20 screens, light and dark, 1280 px: Tab reached every visible control and each focused control showed an outline. The only controls that Tab skips are the unchecked radios of the version compare groups (name=from, name=to). That is native radio-group behaviour: the arrow keys move inside the group.
- Final screenshot run on the committed code: 80 shots, 0 overflow, 0 axe findings. mise run check passed again.

Fix request from review (sidebar, phone tab bar):
- The sidebar column now fills the page height (background and border reach the bottom of a long page). Its content sits in an inner element with position: sticky and a height of 100dvh, so the navigation and the status stay in view while the content scrolls. Measured in headless Chrome at 1280 px, light and dark: agent editor page 4249 px, sidebar 4249 px; settings page 1927 px, sidebar 1927 px. After a scroll to the page end, the inner sidebar is at top 0 and bottom 900 (the viewport height).
- Tab bars that scroll sideways (.scroll-x) show a shadow at each edge where more items exist. The shadow goes away at the start and at the end. At 390 px, the inspect tab bar has scrollWidth 682 and clientWidth 366, overflow-x auto, and no page overflow. Keyboard focus on the last tab (Approvals) scrolls it into view (left 284, right 378). The phone top navigation fits and shows no shadow.
- Fixed on the way: the default --hg-scroll-bg in .scroll-x replaced the value that .nav-links set, so the cover had the page colour, not the navigation colour. The default is now a var() fallback.
- Rerun after the merge of impl2: 80 screenshots with 0 overflow and 0 axe findings, keyboard check unchanged (only the native radio groups), mise run check passed.

Superseded 2026-11-30 by TASK-73: the operator dropped the goal to match the HA look.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-11-21 22:31
---
Proposal for follow-up work (not created): check each screen in the real HA through Ingress at phone and desktop width, with the default theme, a custom theme and its dark mode, and in the HA Companion app. This closes AC #3 (live part) and AC #7.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Gave the management UI the HA look and the HA theme. Added src/theme/tokens.css (HA default palette plus --hg-* tokens for colour, type, spacing, radius and elevation), src/theme/haTheme.ts (copies the computed HA theme of the same-origin parent document, follows its changes with a MutationObserver, falls back to the HA default light or dark theme from prefers-color-scheme), and shared components in src/components/ui (PageHeader, Card, Tabs, TableWrap, CodeBlock, StatusChip, Dialog, Loading, EmptyState). Rewrote styles.css on the tokens and moved every screen to the components and the state rules. No API change, no new npm dependency. Verified with vitest (theme fallback, fake parent, contrast pairs), mise run check, mise run smoke-app, and 80 headless Chrome screenshots (20 screens, 390/1280 px, light/dark) with 0 overflow and 0 axe findings. Open: AC #7 through Ingress and the live part of AC #3.
<!-- SECTION:FINAL_SUMMARY:END -->
