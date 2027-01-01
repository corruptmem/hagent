// The UI parts of the machine harness (TASK-210.3, design-machine).
import { NEW_AGENT_TEXT } from "../../help";
import { registerHarnessUi } from "../registry";

registerHarnessUi("machine", {
  newAgentIntro: NEW_AGENT_TEXT.machineIntro,
  newAgent: () => import("./NewMachineAgent"),
  // The chat: messages, steps, questions and the inbox (TASK-210.16).
  chatView: () => import("./MachineChat"),
  // The links that the agent made (TASK-297.5).
  agentBar: () => import("./HeaderLinks"),
  // The count of the open pins (TASK-210.22).
  topBar: () => import("./PinsButton"),
  // The starts, stops and crashes, and the web requests, in the /report
  // panel (TASK-210.9, TASK-210.39).
  report: () => import("./ReportStates"),
  // The quota state of the machine pool (TASK-210.32) and the machines that
  // no agent has (TASK-292.8).
  health: () => import("./MachineHealth"),
  // /versions holds the versions
  // (TASK-210.7), /report the report (TASK-231.10).
  tabPanels: { versions: "versions", report: "report" },
});
