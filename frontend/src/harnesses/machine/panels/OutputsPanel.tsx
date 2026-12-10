import { useState } from "react";
import { Outputs } from "../../../lazyScreens";
import type { PanelProps } from "./registry";

/** The managed outputs of the agent. */
export default function OutputsPanel({ agentId }: PanelProps) {
  const [selected, setSelected] = useState<string | null>(null);
  return (
    <Outputs agentId={agentId} selected={selected} onSelect={setSelected} />
  );
}
