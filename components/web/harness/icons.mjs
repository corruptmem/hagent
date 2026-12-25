// Draws the icons of the installed web app from the logo (TASK-267.3).
//
// Usage: PW_CORE=<path of playwright-core> node harness/icons.mjs
// Run it after a change of public/favicon.svg.
import fs from "node:fs";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PW_CORE ?? "playwright-core");
const root = new URL("../public/", import.meta.url);
const logo = fs.readFileSync(new URL("favicon.svg", root), "utf8");
const FILL = /<rect width="32" height="32" rx="9" fill="(#[0-9a-f]{6})"\/>/;
const colour = FILL.exec(logo)?.[1];
if (!colour) throw new Error("favicon.svg has no background square");
const house = logo.replace(FILL, "");

// A phone cuts its own corners, so these icons fill the square. iOS shows a
// clear pixel black. A maskable icon keeps the drawing in the middle circle
// with 80 % of the width.
const ICONS = [
  { file: "icon-192.png", size: 192, svg: logo },
  { file: "icon-512.png", size: 512, svg: logo },
  { file: "maskable-512.png", size: 512, svg: house, part: 0.86 },
  { file: "apple-touch-icon.png", size: 180, svg: house, part: 1 },
];

const browser = await chromium.launch({
  executablePath: process.env.CHROME ?? "/usr/bin/google-chrome",
});
const page = await browser.newPage();
fs.mkdirSync(new URL("icons/", root), { recursive: true });
for (const { file, size, svg, part } of ICONS) {
  await page.setViewportSize({ width: size, height: size });
  await page.setContent(
    `<style>body{margin:0;height:100vh;display:grid;place-items:center;
     background:${part ? colour : "transparent"}}
     svg{width:${String((part ?? 1) * 100)}vw}</style>${svg}`,
  );
  fs.writeFileSync(
    new URL(`icons/${file}`, root),
    await page.screenshot({ omitBackground: !part }),
  );
}
await browser.close();
