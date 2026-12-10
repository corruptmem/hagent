import { useId, useState } from "react";
import { NEW_AGENT_TEXT } from "../../help";
import { BriefGuide } from "../BriefGuide";
import { NewAgentForm } from "../NewAgentForm";
import type { NewAgentProps } from "../registry";

/** The creation screen of a code agent (TASK-105, TASK-231.3): the name
 * and the brief (the operator instructions, optional), with the brief
 * guide beside the form. */
export default function NewCodeAgent({ kind }: NewAgentProps) {
  const [operator, setOperator] = useState("");
  const id = useId();
  return (
    <NewAgentForm
      kind={kind}
      fields={() => ({
        operator_instructions: operator.trim() ? operator : null,
      })}
      aside={<BriefGuide />}
    >
      <div className="new-agent-field">
        <label className="new-agent-label" htmlFor={id}>
          {NEW_AGENT_TEXT.brief}
        </label>
        <p className="new-agent-hint" id={`${id}-hint`}>
          {NEW_AGENT_TEXT.briefHint}
        </p>
        <textarea
          id={id}
          data-path="operator_instructions"
          rows={12}
          aria-describedby={`${id}-hint`}
          placeholder={NEW_AGENT_TEXT.briefPlaceholder}
          value={operator}
          onChange={(e) => {
            setOperator(e.target.value);
          }}
        />
      </div>
    </NewAgentForm>
  );
}
