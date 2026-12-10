import { useState } from "react";
import { DEFINITION_FIELDS } from "../../help";
import { NewAgentForm } from "../NewAgentForm";
import type { NewAgentProps } from "../registry";

/** The creation screen of a pipeline agent: the name and the instructions
 * (TASK-105). */
export default function NewPipelineAgent({ kind }: NewAgentProps) {
  const [instructions, setInstructions] = useState("");
  return (
    <NewAgentForm
      kind={kind}
      fields={() => ({
        ...(instructions.trim() ? { instructions } : {}),
        operator_instructions: null,
      })}
    >
      <label>
        <span className="new-agent-label">
          {DEFINITION_FIELDS.instructions?.label ?? "Instructions"}
        </span>
        <textarea
          data-path="instructions"
          rows={8}
          value={instructions}
          onChange={(e) => {
            setInstructions(e.target.value);
          }}
        />
      </label>
    </NewAgentForm>
  );
}
