/** The part of the machine harness in the top bar: the links of the agent
 * (TASK-297.5) and the open pins (TASK-210.22). */
import { HeaderLinks } from "./HeaderLinks";
import PinsButton from "./PinsButton";

export default function MachineTopBar({ agentId }: { agentId: string }) {
  return (
    <>
      <HeaderLinks agentId={agentId} />
      <PinsButton agentId={agentId} />
    </>
  );
}
