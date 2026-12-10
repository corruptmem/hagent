// The UI parts of the code harness (ADR 2026-11-28).
import { NEW_AGENT_TEXT } from "../../help";
import { registerHarnessUi } from "../registry";

registerHarnessUi("code", {
  newAgentIntro: NEW_AGENT_TEXT.codeIntro,
  newAgent: () => import("./NewCodeAgent"),
});
