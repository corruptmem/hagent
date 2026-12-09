// The UI parts of the machine harness (TASK-210.3, design-machine).
import { registerHarnessUi } from "../registry";

registerHarnessUi("machine", {
  newAgent: () => import("./NewMachineAgent"),
});
