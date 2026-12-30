/** The cards of the machine harness on the System health page. */
import { PoolHealth } from "./PoolHealth";
import { UnknownMachines } from "./UnknownMachines";

export default function MachineHealth() {
  return (
    <>
      <UnknownMachines />
      <PoolHealth />
    </>
  );
}
