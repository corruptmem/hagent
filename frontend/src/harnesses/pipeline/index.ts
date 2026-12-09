// The UI parts of the pipeline harness (ADR 2026-11-22).
import { registerHarnessUi } from "../registry";

registerHarnessUi("pipeline", {
  newAgent: () => import("./NewPipelineAgent"),
});
