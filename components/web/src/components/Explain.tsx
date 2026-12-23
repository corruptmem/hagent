import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { TERMS, type TermId } from "../help";

interface Place {
  top: number;
  left: number;
  width: number;
}

const MARGIN = 8;
const MAX_WIDTH = 320;

/**
 * An explanation that a person opens in place (a toggletip). The button
 * shows "?" and has the name "About <term>". A press shows the text below
 * the button, and a status region announces it to a screen reader. Escape,
 * a second press or a press outside closes it. Escape closes only the
 * toggletip, not a panel or a dialog around it.
 *
 * The bubble has a fixed position, so that a scroll container (TableWrap)
 * does not cut it and the page does not scroll sideways. It stays inside
 * the viewport at phone width, and closes when the page scrolls.
 */
export function Explain({ term }: { term: TermId }) {
  const { name, text } = TERMS[term];
  return <Toggletip name={name}>{text}</Toggletip>;
}

/**
 * A toggletip with any text (TASK-105): the "?" button "About <name>" and
 * the text below it. Help text of a form field or a section shows here, not
 * as a paragraph on the screen.
 */
export function Toggletip({
  name,
  children,
}: {
  name: string;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [place, setPlace] = useState<Place | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const root = useRef<HTMLSpanElement>(null);
  const id = useId();

  useLayoutEffect(() => {
    if (!open || !button.current) return;
    const rect = button.current.getBoundingClientRect();
    const viewport = document.documentElement.clientWidth || window.innerWidth;
    const width = Math.min(MAX_WIDTH, Math.max(0, viewport - 2 * MARGIN));
    const left = Math.min(
      Math.max(MARGIN, rect.left),
      Math.max(MARGIN, viewport - width - MARGIN),
    );
    setPlace({ top: rect.bottom + 4, left, width });
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const close = () => {
      setOpen(false);
    };
    // A capture listener runs before the React handlers. It marks the
    // Escape as handled (`preventDefault`), so that a side panel or a
    // modal around the toggletip stays open (TASK-183).
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        setOpen(false);
        button.current?.focus();
      }
    };
    const onPointer = (e: PointerEvent) => {
      if (root.current && !root.current.contains(e.target as Node)) close();
    };
    document.addEventListener("keydown", onKey, true);
    document.addEventListener("pointerdown", onPointer);
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      document.removeEventListener("keydown", onKey, true);
      document.removeEventListener("pointerdown", onPointer);
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [open]);

  return (
    <span className="explain" ref={root}>
      <button
        ref={button}
        type="button"
        className="explain-button"
        aria-label={`About ${name}`}
        aria-expanded={open}
        aria-controls={id}
        onClick={() => {
          setOpen(!open);
        }}
      >
        ?
      </button>
      <span id={id} role="status" className="explain-region">
        {open ? (
          <span
            className="explain-bubble"
            style={
              place
                ? { top: place.top, left: place.left, width: place.width }
                : undefined
            }
          >
            {children}
          </span>
        ) : null}
      </span>
    </span>
  );
}

/**
 * A table header cell with an explanation. The header keeps its plain name
 * (`aria-label`), so that a screen reader reads "Path" in each cell, not
 * the button name too.
 */
export function ExplainedHeader({
  label,
  term,
  className,
}: {
  label: string;
  term: TermId;
  className?: string;
}) {
  return (
    <th aria-label={label} className={className}>
      {label}
      <Explain term={term} />
    </th>
  );
}
