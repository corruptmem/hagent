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
const HOUSE = hexId(0xb001, 1);
const SKILL = hexId(0x5c01, 1);
const RULE = hexId(0xe001, 2);
const APPROVAL = hexId(0xd001, 2);
const NOW = Date.parse("2026-11-30T12:00:00Z");

/** [name, path] of each screen. A function path reads IDs in the page. */
const SCREENS = [
  ["agents", "agents"],
  ["agent-new", "agents/new"],
  ["knowledge", "knowledge"],
  ["knowledge-store", `knowledge/${HOUSE}?path=notes&file=notes/tariff.md`],
  ["skills", "skills"],
  ["skill", `skills/${SKILL}`],
  ["inspect-invocations", "inspect/invocations"],
  [
    "inspect-trace",
    async (page) =>
      `inspect/invocations/${await firstInvocation(page, ASSIST, "agent_turn")}`,
  ],
  ["inspect-rules", "inspect/rules"],
  ["inspect-schedules", "inspect/schedules"],
  ["inspect-permissions", "inspect/permissions"],
  ["inspect-changes", "inspect/changes"],
  ["inspect-cost", "inspect/cost"],
  ["inspect-approvals", "inspect/approvals"],
  ["inspect-approval", `inspect/approvals/${APPROVAL}`],
  ["settings", "settings"],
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
  ["code-invocations", `agents/${HEATING}/invocations`],
  [
    "code-trace",
    async (page) =>
      `agents/${HEATING}/invocations/${await firstInvocation(page, HEATING, "conversation")}`,
  ],
  [
    "code-trace-panel",
    async (page) =>
      `agents/${HEATING}/invocations?trace=${await firstInvocation(page, HEATING, "conversation")}`,
  ],
  ["code-cost", `agents/${HEATING}/cost`],
  ["code-approvals", `agents/${HEATING}/approvals`],
  ["code-outputs", `agents/${HEATING}/outputs`],
  ["code-output-history", `agents/${HEATING}/outputs?output=flow_target`],
  ["code-schedules", `agents/${HEATING}/schedules`],
  ["code-definition", `agents/${HEATING}`],
  ["code-permissions", `agents/${HEATING}/permissions`],
  ["code-test", `agents/${HEATING}/test`],
  ["pipeline-chat", `agents/${ENERGY}/chat`],
  [
    "pipeline-workspace",
    `agents/${ENERGY}/workspace?path=reports&file=reports%2F2026-11.md`,
  ],
  ["pipeline-pipeline", `agents/${ENERGY}/pipeline`],
  ["pipeline-rules", `agents/${ENERGY}/rules`],
  ["pipeline-rule", `agents/${ENERGY}/rules/${RULE}`],
  ["pipeline-versions", `agents/${ENERGY}/versions`],
  ["pipeline-definition", `agents/${ENERGY}`],
  ["pipeline-invocations", `agents/${ENERGY}/invocations`],
  ["pipeline-cost", `agents/${ENERGY}/cost`],
  ["assist-chat", `agents/${ASSIST}/chat`],
];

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
 * Runs in the page. Returns `small`: each visible control with a touch
 * target under 44 by 44 px, and `cut`: each element that ends right of the
 * window outside a box that scrolls or clips sideways. The target of a
 * control is its box, grown by an absolute ::after box (styles.css, "Touch
 * targets at phone width"). Exempt: a link in running text (WCAG 2.5.8),
 * a link in an invocation row (the whole row takes the tap) and a bar of
 * the activity chart (the filter chips do the same).
 */
function auditPage() {
  const W = innerWidth;
  const MIN = 44;
  const CONTROLS =
    "a[href],button,input:not([type=hidden]),select,textarea,summary,[role=tab]";
  const px = (v) => (v.endsWith("px") ? Number.parseFloat(v) : 0);
  const small = [];
  for (const el of document.querySelectorAll(CONTROLS)) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    const cs = getComputedStyle(el);
    if (cs.visibility === "hidden") continue;
    if (el.closest(".visually-hidden,.activity-row,.activity-chart")) continue;
    if (el.tagName === "A" && cs.display === "inline" && el.closest("p,li"))
      continue;
    // A control inside a label: the label takes the tap.
    const label = el.closest("label");
    const box =
      label && el.tagName === "INPUT" ? label.getBoundingClientRect() : r;
    let w = box.width;
    let h = box.height;
    const after = getComputedStyle(el, "::after");
    if (after.content !== "none" && after.position === "absolute") {
      w = Math.max(w, r.width - px(after.left) - px(after.right));
      h = Math.max(h, r.height - px(after.top) - px(after.bottom));
    }
    if (w < MIN - 0.5 || h < MIN - 0.5) {
      const text = (
        el.getAttribute("aria-label") ||
        el.textContent ||
        el.getAttribute("placeholder") ||
        ""
      )
        .trim()
        .slice(0, 30);
      small.push(
        `${el.tagName.toLowerCase()}.${[...el.classList].join(".")} [${text}] ${Math.round(w)}x${Math.round(h)}`,
      );
    }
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
  return { small: [...new Set(small)], cut: [...new Set(cut)].slice(0, 20) };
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
    for (const [name, target] of SCREENS) {
      if (!filter.test(name)) continue;
      const path = typeof target === "function" ? await target(page) : target;
      await page.goto(APP + path);
      await page.waitForTimeout(1200);
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - innerWidth,
      );
      // A row that scrolls in its own box (the nav, the tabs) does not
      // widen the page, so measure it on its own.
      const navOverflow = await page.evaluate(() => {
        const nav = document.querySelector(".nav-links");
        return nav ? nav.scrollWidth - nav.clientWidth : 0;
      });
      // Touch targets under 44 px and content cut at the right edge
      // (TASK-106). Only at phone width: a desktop has a mouse.
      const audit = width <= 720 ? await page.evaluate(auditPage) : {};
      const file = `${out}/${name}-${width}-${scheme}.png`;
      await page.screenshot({ path: file, fullPage: true });
      report.push({ name, width, scheme, overflow, navOverflow, ...audit });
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
        r.overflow > 0 || r.navOverflow > 0 || r.small?.length || r.cut?.length,
    )
    .map(
      (r) =>
        `${r.name}-${r.width}: ${r.overflow}px overflow, ${r.navOverflow}px nav overflow` +
        (r.small?.length ? `, small targets: ${r.small.join("; ")}` : "") +
        (r.cut?.length ? `, cut: ${r.cut.join("; ")}` : ""),
    )
    .join("\n") || "no overflow, no small targets",
);
