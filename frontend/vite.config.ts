import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The app serves the build under the Ingress base path. With base "./",
// every asset URL in index.html is relative, and the <base> element that
// the app adds resolves it.
const appUrl = process.env.HAGENT_APP_URL ?? "http://127.0.0.1:8099";

export default defineConfig({
  base: "./",
  plugins: [react()],
  build: { outDir: "dist", emptyOutDir: true },
  server: {
    proxy: {
      "/api": { target: appUrl, ws: true, changeOrigin: false },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    // Each test file gets its own VM context: a new window, new globals and
    // new modules. The process stays, so it loads jsdom and the packages one
    // time, not one time for each file. This halves the CPU time (TASK-236).
    // Only `process.env` and the objects of the Node modules are shared: a
    // test that changes them must restore them.
    pool: "vmForks",
    setupFiles: ["./src/test/setup.ts"],
    // The default (5 s) is too short while parallel test runs share the
    // CPU. The limit only stops a test that hangs.
    testTimeout: 30_000,
  },
});
