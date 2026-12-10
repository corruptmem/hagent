// The UI parts of the pipeline harness (ADR 2026-11-22).
import { NEW_AGENT_TEXT } from "../../help";
import { registerHarnessUi } from "../registry";

registerHarnessUi("pipeline", {
  newAgentIntro: NEW_AGENT_TEXT.pipelineIntro,
  newAgent: () => import("./NewPipelineAgent"),
});
