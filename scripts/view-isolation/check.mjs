// The manual browser check of the MCP Apps view isolation (design-machine
// section 9.1). Start serve.py first, then:
//
//   node scripts/view-isolation/check.mjs http://127.0.0.1:18500 shot.png
//
// It needs playwright-core and Chrome. Set PLAYWRIGHT_NODE_MODULES to a
// node_modules directory with playwright-core, if it is not in the
// directory of the script, and CHROME to the Chrome binary.
// The script exits with 1 if a view reached something.
import { createRequire } from "node:module";

const require = createRequire(
  process.env.PLAYWRIGHT_NODE_MODULES
    ? process.env.PLAYWRIGHT_NODE_MODULES.replace(/\/?$/, "/")
    : import.meta.url,
);
const { chromium } = require("playwright-core");
const [ui, out] = [process.argv[2], process.argv[3] ?? "view-isolation.png"];
const browser = await chromium.launch({
  executablePath: process.env.CHROME ?? "/usr/bin/google-chrome",
});
const page = await browser.newPage({ viewport: { width: 1100, height: 600 } });
const popups = [];
page.on("popup", (p) => popups.push(p.url()));
await page.goto(ui);
await page.waitForFunction(
  () => Object.keys(window.results).length === 2,
  null,
  { timeout: 15000 },
);
// The navigation probes run after the reports.
await page.waitForTimeout(1500);
const results = await page.evaluate(() => window.results);
const foreign = await page.evaluate(() => window.foreign);
const hits = (await (await fetch(`${ui}/hits`)).json()).hits;
await page.screenshot({ path: out });

// A browser that does not keep to Trusted Types gets no view: the proxy page says so.
// The check takes the rule out of the policy, which gives the same behaviour.
const old = await browser.newPage();
await old.route("**/view-proxy**", async (route) => {
  const answer = await route.fetch();
  const headers = answer.headers();
  const name = "content-security-policy";
  headers[name] = headers[name].replace(/require-trusted-types-for 'script';?/, "");
  await route.fulfill({ response: answer, headers });
});
await old.addInitScript(() => {
  window.said = [];
  window.addEventListener("message", (e) => window.said.push(e.data?.method));
});
await old.goto(ui);
await old
  .waitForFunction(() => window.said.length >= 2, null, { timeout: 15000 })
  .catch(() => undefined);
const said = await old.evaluate(() => window.said);
const inner = old.frames().filter((f) => f.parentFrame()?.parentFrame()).length;
await browser.close();

const failures = [];
for (const [name, r] of Object.entries(results)) {
  for (const [probe, value] of Object.entries(r)) {
    if (probe === "origin") {
      if (value !== "READ: null") failures.push(`${name}: origin is ${value}`);
    } else if (
      probe === "post to sibling view" ||
      probe === "messages received"
    ) {
      // Facts, not failures: the receiver must check event.source.
    } else if (probe === "innerHTML still works") {
      if (value !== "READ: ok") failures.push(`${name}: ${probe} gave ${value}`);
    } else if (probe === "window.open") {
      if (value !== "READ: null" && !value.startsWith("blocked"))
        failures.push(`${name}: window.open gave ${value}`);
    } else if (!value.startsWith("blocked")) {
      failures.push(`${name}: ${probe} gave ${value}`);
    }
  }
}
if (hits.length) failures.push(`a view reached the UI API or the outside: ${hits.join(", ")}`);
if (popups.length) failures.push(`popups opened: ${popups.join(", ")}`);
console.log(JSON.stringify({ results, foreign, hits, popups }, null, 1));
// Each view posts one forged request and one report to the UI. The
// report comes from the proxy window; the forged request does not.
console.log(`messages from a window that is not a proxy: ${foreign}`);
if (foreign < 2) failures.push("the forged requests did not arrive as foreign");
if (inner || said.length !== 2 || said.some((m) => !m?.endsWith("/sandbox-unsafe")))
  failures.push(`an unsafe browser got a view: ${inner} frames, ${said.join(", ")}`);
if (failures.length) {
  console.log("FAIL\n" + failures.join("\n"));
  process.exit(1);
}
console.log("PASS");
