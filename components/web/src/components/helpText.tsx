import { INTROS, type FieldText, type IntroId } from "../help";
import { Toggletip } from "./Explain";
import { helpContent, helpId } from "./helpProps";
import { useScopedAgent } from "../screens/inspect/scope";
import "./helpTip.css";

/**
 * The help text of a control that is not a `Field`: a "?" toggletip. Give the control
 * `aria-describedby={helpId(path)}`.
 */
export function HelpText({ path, text }: { path: string; text: FieldText }) {
  // The text shows in the toggletip (TASK-105). The hidden copy keeps the
  // description of the control.
  return (
    <>
      <span className="help-tip">
        <Toggletip name={text.name ?? (text.label || "this field")}>
          {helpContent(text)}
        </Toggletip>
      </span>
      <span className="visually-hidden" id={helpId(path)}>
        {helpContent(text)}
      </span>
    </>
  );
}

/**
 * The introduction of a screen or a tab: one short sentence. In the agent
 * view, an inspect screen shows the text for one agent.
 */
export function Intro({ id }: { id: IntroId }) {
  const scoped = useScopedAgent();
  const text: { all: string; agent?: string } = INTROS[id];
  return (
    <p className="intro">{scoped && text.agent ? text.agent : text.all}</p>
  );
}
