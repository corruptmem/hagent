// The UI parts of the machine harness (TASK-210.3, design-machine).
import { registerHarnessUi } from "../registry";

registerHarnessUi("machine", {
  newAgent: () => import("./NewMachineAgent"),
  // The chat: messages, steps, questions and the inbox (TASK-210.16).
  chatView: () => import("./MachineChat"),
  // The versions, the revert and /mnt/broken (TASK-210.7).
  screens: { machine: () => import("./MachineScreen") },
});
