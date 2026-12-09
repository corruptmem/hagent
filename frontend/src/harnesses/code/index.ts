// The UI parts of the code harness (ADR 2026-11-28).
import { registerHarnessUi } from "../registry";

registerHarnessUi("code", {
  newAgent: () => import("./NewCodeAgent"),
});
