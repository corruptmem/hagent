import { useLayoutEffect, useRef, useState } from "react";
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
  const ref = useRef<HTMLParagraphElement>(null);
  const [open, setOpen] = useState(false);
  const [long, setLong] = useState(false);
  // The text shows two lines (task-56). "More" shows the rest. The text
  // stays in the document, so a screen reader reads all of it.
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || open) return;
    const measure = () => {
      setLong(el.scrollHeight > el.clientHeight + 1);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => {
      observer.disconnect();
    };
  }, [open]);
  return (
    <div className={open ? "intro-wrap open" : "intro-wrap"}>
      <p className="intro" ref={ref}>
        {scoped && text.agent ? text.agent : text.all}
      </p>
      {long || open ? (
        <button
          type="button"
          className="link intro-more"
          aria-expanded={open}
          onClick={() => {
            setOpen(!open);
          }}
        >
          {open ? "Less" : "More"}
        </button>
      ) : null}
    </div>
  );
}
