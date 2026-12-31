/** The manifest of a machine image (TASK-297.1), with a setting of each type. */
import type { ImageManifest } from "../../api/machineNew";

export const MANIFEST: ImageManifest = {
  manifest: 1,
  name: "Default agent",
  description: "An agent for the home.",
  skills: [
    {
      name: "systemd-services",
      title: "Services",
      description: "Runs a program as a service.",
      default: true,
    },
    { name: "charts", title: "Charts", description: "Draws.", default: false },
  ],
  settings: [
    {
      key: "AGENTD_HISTORY_TOKENS",
      type: "choice",
      label: "Length of the history",
      help: "How much of the chat the model reads.",
      default: "60000",
      choices: [
        { value: "20000", label: "Short", hint: "Costs less" },
        { value: "60000", label: "Normal", hint: "" },
      ],
    },
    { key: "SEARCH", type: "toggle", label: "Search", help: "", default: true },
    { key: "TONE", type: "text", label: "Tone", help: "", default: "calm" },
    {
      key: "STEPS",
      type: "number",
      label: "Steps",
      help: "",
      default: 20,
      min: 1,
      max: 100,
      integer: false,
    },
    {
      key: "SMALL",
      type: "model",
      label: "Small model",
      help: "",
      default: null,
    },
    {
      key: "EFFORT",
      type: "effort",
      label: "Effort",
      help: "",
      default: "low",
    },
    {
      key: "TOKENS",
      type: "number",
      label: "Tokens",
      help: "",
      default: 4096,
      min: null,
      max: null,
      integer: true,
    },
    {
      key: "PREFIX",
      type: "choice",
      label: "Prefix",
      help: "",
      default: "a",
      choices: [
        { value: "a", label: "Letter", hint: "" },
        { value: "", label: "No prefix", hint: "" },
      ],
    },
  ],
};
