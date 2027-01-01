import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

// The picture of an image output (TASK-272) and of a chat message (TASK-315). An `<img>` does not use `fetch`,
// so the fake API cannot answer it. The app never sends SVG; this is a drawing
// for the screenshot only.
const PICTURE = `<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360">
  <rect width="640" height="360" fill="#9ec9e2"/>
  <rect y="190" width="640" height="170" fill="#6b4a2f"/>
  ${[80, 200, 320, 440, 560].map((x) => `<circle cx="${String(x)}" cy="210" r="42" fill="#4f8a3c"/>`).join("")}
</svg>`;

const pictures: Plugin = {
  name: "harness-pictures",
  configureServer(server) {
    server.middlewares.use((req, res, next) => {
      const url = req.url ?? "";
      const file = /^\/api\/agents\/\w+\/machine\/files\/file-\w+(\w)$/.exec(
        url,
      );
      // The file with the last digit 9 is gone.
      if (file?.[1] === "9") {
        res.statusCode = 404;
        res.end();
        return;
      }
      if (!file && !/^\/api\/agents\/\w+\/outputs\/\w+\/image\?/.test(url)) {
        next();
        return;
      }
      res.setHeader("Content-Type", "image/svg+xml");
      res.end(PICTURE);
    });
  },
};

// The screenshot harness: the UI with the fake API of harness/fakeApi.ts.
// The root is harness/, so each unknown path serves harness/index.html.
export default defineConfig({
  root: import.meta.dirname,
  base: "/",
  publicDir: "../public",
  plugins: [react(), pictures],
  server: { port: 5199, strictPort: true, fs: { allow: [".."] } },
});
