import { useState } from "react";
import { DEFINITION_FIELDS } from "../../help";
import { NewAgentForm } from "../NewAgentForm";
import type { NewAgentProps } from "../registry";

/** The creation screen of a code agent: the name and the operator
 * instructions (TASK-105). */
export default function NewCodeAgent({ kind }: NewAgentProps) {
  const [operator, setOperator] = useState("");
  return (
    <NewAgentForm
      kind={kind}
      fields={() => ({
        operator_instructions: operator.trim() ? operator : null,
      })}
    >
      <label>
        {DEFINITION_FIELDS.operator_instructions?.label ??
          "Operator instructions"}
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
