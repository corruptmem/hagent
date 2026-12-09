// The UI parts of the machine harness (TASK-210.3, design-machine).
import { registerHarnessUi } from "../registry";

registerHarnessUi("machine", {
  newAgent: () => import("./NewMachineAgent"),
  // The AG-UI runs in the chat (TASK-210.5).
  runView: () => import("./RunView"),
});
