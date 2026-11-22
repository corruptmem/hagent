import { INTROS, type FieldText, type IntroId } from "../help";
import { helpContent, helpId } from "./helpProps";
import { useScopedAgent } from "../screens/inspect/scope";

/**
 * A help text below a control that is not a `Field`. Give the control
 * `aria-describedby={helpId(path)}`.
 */
export function HelpText({ path, text }: { path: string; text: FieldText }) {
  return (
    <small className="help" id={helpId(path)}>
      {helpContent(text)}
    </small>
  );
}

/**
 * The introduction of a screen or a tab. In the agent view, an inspect
 * screen shows the text for one agent.
 */
export function Intro({ id }: { id: IntroId }) {
  const scoped = useScopedAgent();
  const text: { all: string; agent?: string } = INTROS[id];
  return (
    <p className="intro">{scoped && text.agent ? text.agent : text.all}</p>
  );
}
