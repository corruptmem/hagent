import { Permissions } from "../../../screens/inspect/Permissions";
import { MachineChatModel } from "../MachineChatModel";
import type { PanelProps } from "./registry";

/** The chat model and the permissions of the agent. */
export default function PermissionsPanel({ agentId }: PanelProps) {
  return (
    <div className="machine-screen">
      <MachineChatModel agentId={agentId} />
      <Permissions />
    </div>
  );
}
