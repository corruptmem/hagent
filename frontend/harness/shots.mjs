// Screenshots of every screen of the harness (see harness/README.md).
//
// Usage: PW_CORE=<path of playwright-core> node harness/shots.mjs <out dir>
//          [filter regex] [widths] [schemes]
// The harness server (`npm run harness`) must run on port 5199.
import fs from "node:fs";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PW_CORE ?? "playwright-core");

const APP = process.env.HARNESS_URL ?? "http://127.0.0.1:5199/";
const out = process.argv[2];
if (!out) throw new Error("Give the output folder.");
const filter = new RegExp(process.argv[3] ?? ".");
const widths = (process.argv[4] ?? "360,390,430,1440").split(",").map(Number);
const schemes = (process.argv[5] ?? "light,dark").split(",");
fs.mkdirSync(out, { recursive: true });

// The same IDs as harness/seed/util.ts hexId.
const hexId = (tag, n) =>
  (
    tag.toString(16).padStart(4, "0") +
    "0".repeat(20) +
    n.toString(16).padStart(8, "0")
  ).slice(0, 32);
const HEATING = hexId(0xa001, 1);
const ENERGY = hexId(0xa001, 3);
const ASSIST = hexId(0xa001, 4);
const MACHINE = hexId(0xa001, 7);
const HOUSE = hexId(0xb001, 1);
const COPY = hexId(0xb001, 3);
const SKILL = hexId(0x5c01, 1);
const RULE = hexId(0xe001, 2);
const NOW = Date.parse("2026-11-30T12:00:00Z");

/** Search in the finder of skills, and wait for the list. */
async function findSkills(page, text) {
  await page.getByRole("searchbox", { name: "Find a skill" }).fill(text);
  await page.getByRole("list", { name: "Skills found" }).waitFor();
}

/** [name, path, before] of each screen. A function path reads IDs in the
 * page. `before` (optional) acts on the page before the screenshot. */
const SCREENS = [
  ["agents", "agents"],
  [
    "agents-menu",
    "agents",
    (page) => page.getByRole("button", { name: "Agent kinds" }).click(),
  ],
  ["agents-empty", "agents?empty=1"],
  ["agent-new", "agents/new"],
  ["agent-new-code", "agents/new/code"],
  ["agent-new-pipeline", "agents/new/pipeline"],
  ["agent-new-machine", "agents/new/machine"],
  [
    "agent-new-machine-template",
    "agents/new/machine",
    async (page) => {
      await page.getByLabel("Name").fill("Energy planner");
      await page.getByRole("radio", { name: /Template repository/ }).click();
      const field = page.getByLabel("Repository");
      await field.fill("https://github.com/example/energy-planner-machine");
      await field.press("Enter");
      await page.getByText(/Template found at/).waitFor();
    },
  ],
  [
    "agent-new-machine-ssh",
    "agents/new/machine",
    async (page) => {
      await page.getByLabel("Name").fill("Energy planner");
      await page.getByRole("radio", { name: /Template repository/ }).click();
      const field = page.getByLabel("Repository");
      await field.fill(
        "git@git.example.org:example/energy-planner-machine.git",
      );
      await field.press("Enter");
      await page.getByText(/Template found at/).waitFor();
      await page.getByRole("button", { name: /Branch or tag: main/ }).click();
      await page.getByRole("option", { name: /overnight/ }).click();
      await page.getByText(/5e6f7a8/).waitFor();
    },
  ],
  [
    "agent-new-machine-ssh-menu",
    "agents/new/machine",
    async (page) => {
      await page.getByLabel("Name").fill("Energy planner");
      await page.getByRole("radio", { name: /Template repository/ }).click();
      const field = page.getByLabel("Repository");
      await field.fill(
        "git@git.example.org:example/energy-planner-machine.git",
      );
      await field.press("Enter");
      await page.getByText(/Template found at/).waitFor();
      await page.getByRole("button", { name: /Branch or tag: main/ }).click();
      await page.getByRole("option", { name: /overnight/ }).click();
      await page.getByText(/5e6f7a8/).waitFor();
      await page
        .getByRole("button", { name: /Branch or tag: feature/ })
        .click();
    },
  ],
  [
    "agent-new-machine-custom",
    "agents/new/machine",
    async (page) => {
      await page.getByLabel("Customise skills").check();
      await page.getByLabel("Customise limits").check();
      await page.getByRole("list", { name: "Installed skills" }).waitFor();
    },
  ],
  ["knowledge", "knowledge"],
  [
    "knowledge-new",
    "knowledge",
    (page) => page.getByRole("button", { name: "New store" }).click(),
  ],
  [
    "knowledge-store-settings",
    `knowledge/${COPY}`,
    (page) => page.getByText("Store settings and attached agents").click(),
  ],
  ["knowledge-store", `knowledge/${HOUSE}?path=notes&file=notes/tariff.md`],
  ["skills", "skills"],
  ["skill", `skills/${SKILL}`],
  ["settings-appearance", "settings/general/appearance"],
  ["settings-providers", "settings/general/providers"],
  ["settings-pricing", "settings/general/pricing"],
  ["settings-notifications", "settings/general/notifications"],
  ["settings-system", "settings/general/system"],
  ["health", "health"],
  ...Object.entries({
    pipeline: [
      "budget",
      "models",
      "knowledge",
      "prompts",
      "workspaces",
      "sandbox",
      "retention",
    ],
    code: [
      "budget",
      "models",
      "skills",
      "knowledge",
      "prompts",
      "workspaces",
      "sandbox",
      "retention",
    ],
    machine: ["budget", "models", "network"],
  }).flatMap(([kind, pages]) =>
    pages.map((page) => [
      `settings-${kind}-${page}`,
      `settings/${kind}/${page}`,
    ]),
  ),
  [
    "settings-code-knowledge-estimate",
    "settings/code/knowledge",
    async (page) => {
      await page
        .getByLabel("Embedding model")
        .last()
        .fill("text-embedding-3-large");
      await page.getByRole("button", { name: /^Save\W+Knowledge/ }).click();
      await page.getByRole("dialog").waitFor();
    },
  ],
  // The fake API refuses each confirmation, as after a higher cost (TASK-235).
  [
    "settings-code-knowledge-estimate-changed",
    "settings/code/knowledge",
    async (page) => {
      await page
        .getByLabel("Embedding model")
        .last()
        .fill("text-embedding-3-large");
      await page.getByRole("button", { name: /^Save\W+Knowledge/ }).click();
      await page.getByRole("button", { name: "Make the vectors" }).click();
      await page.getByText("The estimate changed").waitFor();
    },
  ],
  [
    "settings-code-job-edit",
    "settings/code/models",
    (page) =>
      page.getByRole("button", { name: "Change the Advisor model" }).click(),
  ],
  ...[
    ["found", "pdf"],
    ["limit", "limit"],
  ].map(([name, text]) => [
    `settings-code-skills-${name}`,
    "settings/code/skills",
    (page) => findSkills(page, text),
  ]),
  [
    "settings-code-skills-install",
    "settings/code/skills",
    async (page) => {
      await findSkills(page, "pdf");
      await page.getByRole("button", { name: "Install pdf-forms" }).click();
      await page.getByRole("dialog").getByText("# PDF forms").waitFor();
    },
  ],
  ["code-chat", `agents/${HEATING}/chat`],
  ["code-folder", `agents/${HEATING}/code?path=src%2Fheating`],
  [
    "code-files",
    `agents/${HEATING}/code?path=src%2Fheating&file=src%2Fheating%2Frooms.py`,
  ],
  ["code-commits", `agents/${HEATING}/code?view=commits`],
  [
    "code-commit",
    async (page) =>
      `agents/${HEATING}/code?view=commits&commit=${await firstCommit(page)}`,
  ],
  ["code-changes", `agents/${HEATING}/code?view=changes`],
  ["code-brain-push-failed", `agents/${HEATING}/code?fault=brain-push`],
  ["code-report", `agents/${HEATING}/report`],
  [
    "code-trace",
    async (page) =>
      `agents/${HEATING}/invocations/${await firstInvocation(page, HEATING, "conversation")}`,
  ],
  [
    "code-trace-panel",
    async (page) =>
      `agents/${HEATING}/report?trace=${await firstInvocation(page, HEATING, "conversation")}`,
  ],
  ["code-goal", `agents/${HEATING}/chat?view=goal`],
  ["code-outputs", `agents/${HEATING}/chat?view=outputs`],
  [
    "code-output-history",
    `agents/${HEATING}/chat?view=outputs&output=flow_target`,
  ],
  ["code-triggers", `agents/${HEATING}/chat?view=triggers`],
  ["code-definition", `agents/${HEATING}/chat?view=definition`],
  // TASK-242: the switch of the trajectory judge.
  [
    "code-definition-judge",
    `agents/${HEATING}/chat?view=definition`,
    (page) =>
      page
        .locator('[data-path="trajectory_judge.enabled"]')
        .scrollIntoViewIfNeeded(),
  ],
  ["code-permissions", `agents/${HEATING}/chat?view=permissions`],
  ["code-knowledge", `agents/${HEATING}/chat?view=knowledge`],
  ["code-skills", `agents/${HEATING}/chat?view=skills`],
  ["pipeline-chat", `agents/${ENERGY}/chat`],
  [
    "pipeline-workspace",
    `agents/${ENERGY}/workspace?path=reports&file=reports%2F2026-11.md`,
  ],
  ["pipeline-code", `agents/${ENERGY}/code`],
  ["pipeline-rules", `agents/${ENERGY}/rules`],
  ["pipeline-rule", `agents/${ENERGY}/rules/${RULE}`],
  ["pipeline-versions", `agents/${ENERGY}/versions`],
  // The end of the list: the events that the app did not deliver (TASK-233).
  ...[
    ["code", HEATING],
    ["pipeline", ENERGY],
    ["machine", MACHINE],
  ].map(([name, id]) => [
    `${name}-triggers-denied`,
    `agents/${id}/chat?view=triggers`,
    (page) => page.locator(".trigger-denied").last().scrollIntoViewIfNeeded(),
  ]),
  ["pipeline-definition", `agents/${ENERGY}/chat?view=definition`],
  ["pipeline-report", `agents/${ENERGY}/report`],
  ["assist-chat", `agents/${ASSIST}/chat`],
  // The chat scrolls in its own box, so each part has a screenshot.
  ["machine-chat", `agents/${MACHINE}/chat`],
  ["machine-chat-top", `agents/${MACHINE}/chat`, scrollChat(0)],
  ["machine-chat-middle", `agents/${MACHINE}/chat`, scrollChat(0.5)],
  [
    "machine-slash",
    `agents/${MACHINE}/chat`,
    (page) => page.getByRole("button", { name: "Commands" }).click(),
  ],
  // TASK-210.41: the option menu with its hints, and the trace link of a
  // step on hover.
  [
    "machine-option-menu",
    `agents/${MACHINE}/chat`,
    (page) => page.locator(".machine-option-menu").first().click(),
  ],
  [
    "machine-step-trace",
    `agents/${MACHINE}/chat`,
    async (page) => {
      const step = page.locator(".machine-step").last();
      await step.scrollIntoViewIfNeeded();
      await step.hover();
    },
  ],
  ...[
    "files",
    "versions",
    "status",
    "trace",
    "skills",
    "permissions",
    "subscriptions",
    "outputs",
    "brief",
    "budget",
    "report",
    "logs",
    "inbox",
    "pins",
  ].map((name) => [
    `machine-panel-${name}`,
    `agents/${MACHINE}/chat?view=${name}`,
  ]),
  ...[
    ["file", /^main\.py/],
    ["binary", /^data/, /^history\.db/],
    ["cut", /^package\.json/],
  ].map(([name, ...rows]) => [
    `machine-panel-files-${name}`,
    `agents/${MACHINE}/chat?view=files`,
    async (page) => {
      for (const row of rows) {
        await page.getByRole("button", { name: row }).click();
      }
      await page.getByRole("link", { name: /^Download/ }).waitFor();
    },
  ]),
  [
    "machine-panel-files-fault",
    `agents/${MACHINE}/chat?view=files&fault=files`,
  ],
  [
    "machine-panel-versions-cap-full",
    `agents/${MACHINE}/chat?view=versions&fault=cap-full`,
  ],
  [
    "machine-panel-budget-all",
    `agents/${MACHINE}/chat?view=budget&fault=budget`,
  ],
  [
    "machine-panel-report-runs",
    `agents/${MACHINE}/chat?view=report`,
    (page) => page.locator("#report-runs").scrollIntoViewIfNeeded(),
  ],
  ["report-sub-agents", `agents/${MACHINE}/chat?view=report`],
  [
    "machine-panel-budget-low",
    `agents/${MACHINE}/chat?view=budget`,
    (page) =>
      page.getByRole("spinbutton", { name: "Daily budget" }).fill("0.004"),
  ],
  [
    "machine-panel-brief-edit",
    `agents/${MACHINE}/chat?view=brief`,
    (page) =>
      page
        .getByRole("textbox", { name: "Brief" })
        .fill("Watch the boiler pressure."),
  ],
  [
    "machine-panel-status-off",
    `agents/${MACHINE}/chat?view=status&fault=machine-off`,
  ],
  ...["stop-failed", "host-start", "machine-crash"].map((name) => [
    `machine-panel-status-${name}`,
    `agents/${MACHINE}/chat?view=status&fault=${name}`,
  ]),
  ["machine-inbox-not-read", `agents/${MACHINE}/chat?fault=inbox`],
  [
    "machine-panel-status-inbox",
    `agents/${MACHINE}/chat?view=status&fault=inbox`,
  ],
  [
    "machine-panel-logs-names",
    `agents/${MACHINE}/chat?view=logs&fault=log-names`,
  ],
  [
    "machine-panel-status-ask",
    `agents/${MACHINE}/chat?view=status`,
    (page) => page.getByRole("button", { name: "Stop" }).click(),
  ],
  [
    "machine-panel-status-end",
    `agents/${MACHINE}/chat?view=status`,
    (page) =>
      page
        .getByRole("list", { name: "Machine changes" })
        .scrollIntoViewIfNeeded(),
  ],
  [
    "machine-panel-logs-error",
    `agents/${MACHINE}/chat?view=logs`,
    (page) => page.getByRole("button", { name: "Error" }).click(),
  ],
  [
    "machine-panel-skills-empty",
    `agents/${MACHINE}/chat?view=skills&fault=no-skills`,
    (page) => page.getByText("This agent has no skills.").waitFor(),
  ],
  [
    "machine-panel-skills-off",
    `agents/${MACHINE}/chat?view=skills`,
    async (page) => {
      const row = page.getByRole("switch", { name: "report-writing on" });
      await row.click();
      await page.locator(".machine-skill-off", { hasText: "report" }).waitFor();
    },
  ],
  [
    "machine-panel-skills-removed",
    `agents/${MACHINE}/chat?view=skills`,
    async (page) => {
      await page.getByRole("button", { name: "Remove door-checks" }).click();
      await page.getByText("Removed door-checks").waitFor();
    },
  ],
  [
    "machine-panel-skills-found",
    `agents/${MACHINE}/chat?view=skills`,
    (page) => findSkills(page, "pdf"),
  ],
  [
    "machine-panel-skills-preview",
    `agents/${MACHINE}/chat?view=skills`,
    async (page) => {
      await findSkills(page, "pdf");
      await page.getByRole("button", { name: "Install pdf-forms" }).click();
      await page.getByRole("dialog").getByText("# PDF forms").waitFor();
    },
  ],
  ["report-machine", `agents/${MACHINE}/report`],
  [
    "machine-panel-inbox-ask",
    `agents/${MACHINE}/chat?view=inbox`,
    (page) =>
      page.getByRole("button", { name: /^Bin message: Two people/ }).click(),
  ],
];

/** Scroll the chat to a part of its height. */
function scrollChat(part) {
  return (page) =>
    page.evaluate((p) => {
      const box = document.querySelector(".chat-scroll");
      box.scrollTop = (box.scrollHeight - box.clientHeight) * p;
    }, part);
}

async function api(page, path) {
  return page.evaluate(async (p) => (await fetch(p)).json(), path);
}
async function firstInvocation(page, agent, path) {
  const data = await api(
    page,
    `api/inspect/invocations?agent_id=${agent}&path=${path}&limit=1`,
  );
  return data.invocations[0].id;
}
async function firstCommit(page) {
  const data = await api(page, `api/agents/${HEATING}/code/commits`);
  return data.commits[0].id;
}

/**
 * Runs in the page (TASK-106). Returns:
 *
 * - `small`: each visible control with a touch target under 44 by 44 px.
 *   The target is the box of the control, grown by its absolute ::after
 *   box (styles.css, "Touch targets at phone width").
 * - `taps`: with `hits`, each control whose tap area is under 44 by 44 px,
 *   from real taps: the run of points through its centre that reach it,
 *   sideways and up and down. This finds a target that a box clips or that
 *   a neighbour covers, and names the neighbour. A control under an open
 *   sheet and a control of the chat (a virtual list) are not tapped.
 * - `cut`: each element that ends right of the window outside a box that
 *   scrolls or clips sideways.
 *
 * Exempt: a link or an About button in running text (WCAG 2.5.8), a link in an invocation row
 * (the whole row takes the tap) and a bar of the activity chart (the filter
 * chips do the same).
 */
function auditPage({ hits }) {
  const W = innerWidth;
  const MIN = 44;
  const CONTROLS =
    "a[href],button,input:not([type=hidden]),select,textarea,summary,[role=tab]";
  const px = (v) => (v.endsWith("px") ? Number.parseFloat(v) : 0);
  const describe = (el) => {
    const text = (
      el.getAttribute("aria-label") ||
      el.textContent ||
      el.getAttribute("placeholder") ||
      ""
    )
      .trim()
      .slice(0, 30);
    return `${el.tagName.toLowerCase()}.${[...el.classList].join(".")} [${text}]`;
  };
  const controls = [];
  for (const el of document.querySelectorAll(CONTROLS)) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    const cs = getComputedStyle(el);
    if (cs.visibility === "hidden") continue;
    if (el.closest(".visually-hidden,.activity-row,.activity-chart")) continue;
    // The content of a closed section keeps a box in Chrome, but no tap.
    const closed = el.closest("details:not([open])");
    if (closed && !closed.querySelector(":scope > summary")?.contains(el))
      continue;
    if (el.tagName === "A" && cs.display === "inline" && el.closest("p,li"))
      continue;
    // An About button in a sentence is inline too (WCAG 2.5.8).
    if (el.matches("p .explain-button")) continue;
    // A command link of the agent text too.
    if (el.matches(".md-command")) continue;
    controls.push(el);
  }
  const small = [];
  for (const el of controls) {
    const r = el.getBoundingClientRect();
    // A control inside a label: the label takes the tap.
    const label = el.closest("label");
    const box =
      label && el.tagName === "INPUT" ? label.getBoundingClientRect() : r;
    let w = box.width;
    let h = box.height;
    const after = getComputedStyle(el, "::after");
    if (after.content !== "none" && after.position === "absolute") {
      w = Math.max(w, px(after.width));
      h = Math.max(h, px(after.height));
    }
    if (w < MIN - 0.5 || h < MIN - 0.5) {
      small.push(`${describe(el)} ${Math.round(w)}x${Math.round(h)}`);
    }
  }
  const taps = [];
  if (hits) {
    const bar = document.querySelector(".sidebar .nav-links");
    // An open sheet or dialog covers the page: only its controls count.
    const sheet = document.querySelector(
      ".trace-panel.full, .dialog-scrim, .view-modal",
    );
    const owns = (el, label, hit) =>
      hit === el || el.contains(hit) || (label?.contains(hit) ?? false);
    for (const el of controls) {
      // A virtual list renders other rows after a scroll.
      if (el.closest(".chat-scroll")) continue;
      if (sheet && !sheet.contains(el)) continue;
      if (bar?.contains(el)) continue;
      el.scrollIntoView({ block: "center", inline: "center" });
      const label = el.tagName === "INPUT" ? el.closest("label") : null;
      const r = (label ?? el).getBoundingClientRect();
      const cx = r.left + r.width / 2;
      const cy = r.top + r.height / 2;
      const at = (x, y) =>
        x < 0 || y < 0 || x >= W || y >= innerHeight
          ? null
          : document.elementFromPoint(x, y);
      const centre = at(cx, cy);
      // The fixed bar covers the end of the window: the page ends there.
      if (!centre || bar?.contains(centre)) continue;
      if (!owns(el, label, centre)) {
        // Covered by something that is no control: hidden, not small.
        if (centre.closest(CONTROLS))
          taps.push(
            `${describe(el)}: centre on ${describe(centre.closest(CONTROLS))}`,
          );
        continue;
      }
      // The tap area: the run of points through the centre that reach the
      // control, sideways and up and down.
      const run = (dx, dy) => {
        let n = 0;
        let stop = null;
        for (let i = 1; i <= 60; i++) {
          const hit = at(cx + dx * i, cy + dy * i);
          if (!hit) break;
          if (bar && bar.contains(hit)) break;
          if (!owns(el, label, hit)) {
            stop = hit.closest(CONTROLS);
            break;
          }
          n = i;
        }
        return [n, stop];
      };
      const [l, ls] = run(-1, 0);
      const [rr, rs] = run(1, 0);
      const [u, us] = run(0, -1);
      const [d, ds] = run(0, 1);
      const w = l + rr + 1;
      const h = u + d + 1;
      if (w < MIN || h < MIN) {
        const by = [ls, rs, us, ds].filter(Boolean).map((c) => describe(c));
        taps.push(
          `${describe(el)} ${w}x${h}${by.length ? ` next to ${[...new Set(by)].join(", ")}` : ""}`,
        );
      }
    }
    scrollTo(0, 0);
  }
  const cut = [];
  for (const el of document.querySelectorAll("body *")) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.right <= W + 1) continue;
    let box = el.parentElement;
    while (box && box !== document.body) {
      if (getComputedStyle(box).overflowX !== "visible") break;
      box = box.parentElement;
    }
    if (
      box &&
      box !== document.body &&
      box.getBoundingClientRect().right <= W + 1
    )
      continue;
    cut.push(`${el.tagName.toLowerCase()}.${[...el.classList].join(".")}`);
  }
  return {
    small: [...new Set(small)],
    taps: [...new Set(taps)],
    cut: [...new Set(cut)].slice(0, 20),
  };
}

const browser = await chromium.launch({
  executablePath: process.env.CHROME ?? "/usr/bin/google-chrome",
});
const report = [];
for (const scheme of schemes) {
  for (const width of widths) {
    const context = await browser.newContext({
      viewport: { width, height: width < 600 ? 844 : 900 },
      colorScheme: scheme,
      deviceScaleFactor: 1,
      // A 24-hour locale and a fixed zone keep the captures the same.
      locale: "en-GB",
      timezoneId: "Europe/London",
    });
    const page = await context.newPage();
    await page.clock.setFixedTime(NOW);
    const misses = [];
    page.on("console", (m) => {
      if (m.text().includes("[harness] no route")) misses.push(m.text());
    });
    page.on("pageerror", (e) => misses.push(`pageerror: ${e.message}`));
    await page.goto(APP + "agents");
    await page.waitForTimeout(500);
    for (const [name, target, before] of SCREENS) {
      if (!filter.test(name)) continue;
      const path = typeof target === "function" ? await target(page) : target;
      await page.goto(APP + path);
      await page.waitForTimeout(1200);
      if (before) {
        await before(page);
        await page.waitForTimeout(300);
      }
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - innerWidth,
      );
      // A row that scrolls in its own box (the nav, the tabs) does not
      // widen the page, so measure it on its own.
      const navOverflow = await page.evaluate(() => {
        const nav = document.querySelector(".nav-links");
        return nav ? nav.scrollWidth - nav.clientWidth : 0;
      });
      // Touch targets and content cut at the right edge (TASK-106). Only
      // at phone width: a desktop has a mouse. The tap test does not
      // depend on the colours, so it runs in the first scheme only.
      const phone = width <= 720;
      const hits = scheme === schemes[0];
      // The screenshot comes first: the tap test scrolls the boxes.
      const file = `${out}/${name}-${width}-${scheme}.png`;
      // The window grows to the height of the page: the fixed background
      // then fills the capture.
      const size = page.viewportSize();
      const tall = await page.evaluate(
        () => document.documentElement.scrollHeight,
      );
      if (tall > size.height) {
        await page.setViewportSize({ width, height: tall });
        await page.waitForTimeout(200);
      }
      await page.screenshot({ path: file, fullPage: true });
      if (tall > size.height) await page.setViewportSize(size);
      const audit = phone ? await page.evaluate(auditPage, { hits }) : {};
      report.push({ name, width, scheme, overflow, navOverflow, ...audit });
      if (phone) {
        // Second pass: each closed section open, so that its content counts.
        await page.evaluate(() => {
          for (const d of document.querySelectorAll("details")) d.open = true;
        });
        await page.waitForTimeout(800);
        const opened = await page.evaluate(auditPage, { hits });
        report.push({ name: `${name} (open)`, width, scheme, ...opened });
      }
    }
    if (misses.length)
      console.log(`${scheme} ${width}:`, [...new Set(misses)].join("\n"));
    await context.close();
  }
}
await browser.close();
fs.writeFileSync(`${out}/report.json`, JSON.stringify(report, null, 1));
console.log(
  report
    .filter(
      (r) =>
        (r.overflow ?? 0) > 0 ||
        (r.navOverflow ?? 0) > 0 ||
        r.small?.length ||
        r.taps?.length ||
        r.cut?.length,
    )
    .map(
      (r) =>
        `${r.name}-${r.width}: ${r.overflow ?? 0}px overflow, ${r.navOverflow ?? 0}px nav overflow` +
        (r.small?.length ? `, small targets: ${r.small.join("; ")}` : "") +
        (r.taps?.length ? `, missed taps: ${r.taps.join("; ")}` : "") +
        (r.cut?.length ? `, cut: ${r.cut.join("; ")}` : ""),
    )
    .join("\n") || "no overflow, no small targets, no missed taps",
);
