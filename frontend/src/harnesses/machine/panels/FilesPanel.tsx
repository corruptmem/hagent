import { MachineVersionsView } from "../MachineScreen";
import type { PanelProps } from "./registry";

/** The versions and the disk use of the machine. TASK-210.23 adds the
 * files. */
export default function FilesPanel({ agentId }: PanelProps) {
  return <MachineVersionsView agentId={agentId} />;
}
