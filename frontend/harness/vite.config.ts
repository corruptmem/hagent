import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The screenshot harness: the UI with the fake API of harness/fakeApi.ts.
// The root is harness/, so each unknown path serves harness/index.html.
export default defineConfig({
  root: import.meta.dirname,
  base: "/",
  publicDir: "../public",
  plugins: [react()],
  server: { port: 5199, strictPort: true, fs: { allow: [".."] } },
});
