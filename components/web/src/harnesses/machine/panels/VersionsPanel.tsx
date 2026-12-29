/** The versions of this machine and their restore, export and delete actions. */
import { MachineVersionsView } from "../MachineVersions";
import type { PanelProps } from "./registry";

export default function VersionsPanel({ agentId }: PanelProps) {
  return (
    <div className="machine-screen">
      <MachineVersionsView agentId={agentId} />
    </div>
  );
}
