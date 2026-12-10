import { useState } from "react";
import { DEFINITION_FIELDS } from "../../help";
import { NewAgentForm } from "../NewAgentForm";
import type { NewAgentProps } from "../registry";

/** The creation screen of a machine agent (TASK-210.3): the name and the
 * operator instructions. The agent in the machine reads them on `/self`. */
export default function NewMachineAgent({ kind }: NewAgentProps) {
  const [operator, setOperator] = useState("");
  return (
    <NewAgentForm
      kind={kind}
      fields={() => ({
        operator_instructions: operator.trim() ? operator : null,
      })}
    >
      <label>
        <span className="new-agent-label">
          {DEFINITION_FIELDS.operator_instructions?.label ??
            "Operator instructions"}
        </span>
        <textarea
          data-path="operator_instructions"
          rows={8}
          value={operator}
          onChange={(e) => {
            setOperator(e.target.value);
          }}
        />
      </label>
    </NewAgentForm>
  );
}
