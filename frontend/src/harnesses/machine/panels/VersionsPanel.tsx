/**
 * The /versions panel (TASK-231.10): the chat model of the agent
 * (TASK-210.13) and the versions of its machine with the revert, the
 * export and the delete (TASK-210.7). It replaces the Code tab.
 */
import { MachineChatModel } from "../MachineChatModel";
import { MachineVersionsView } from "../MachineVersions";
import type { PanelProps } from "./registry";

export default function VersionsPanel({ agentId }: PanelProps) {
  return (
    <div className="machine-screen">
      <MachineChatModel agentId={agentId} />
      <MachineVersionsView agentId={agentId} />
    </div>
  );
}
