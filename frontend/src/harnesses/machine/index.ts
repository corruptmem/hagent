// The UI parts of the machine harness (TASK-210.3, design-machine).
import { registerHarnessUi } from "../registry";

registerHarnessUi("machine", {
  newAgent: () => import("./NewMachineAgent"),
  // The AG-UI runs in the chat (TASK-210.5).
  runView: () => import("./RunView"),
  // The versions, the revert and /mnt/broken (TASK-210.7).
  screens: { machine: () => import("./MachineScreen") },
});
