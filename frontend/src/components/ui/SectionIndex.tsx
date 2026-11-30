import { useEffect, useRef, useState, type ReactNode } from "react";
import { useMediaQuery } from "./useMediaQuery";

/** The wide layout that has room for the section index. */
export const WIDE_QUERY = "(min-width: 1200px)";

interface Entry {
  id: string;
  label: string;
}

/**
 * A long form with an index of its sections on the right (TASK-73). The
 * index lists the title (`legend`) of each top-level `fieldset`, and each
 * entry scrolls to its section. The index shows only at a wide window; at
 * a narrow window the form keeps its one column. The form stays as it is:
 * the index only reads the titles.
 */
export function SectionIndex({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  const wide = useMediaQuery(WIDE_QUERY);
  const main = useRef<HTMLDivElement>(null);
  const [entries, setEntries] = useState<Entry[]>([]);

  useEffect(() => {
    const root = main.current;
    if (!wide || !root) return;
    let frame = 0;
    const read = () => {
      frame = 0;
      const next: Entry[] = [];
      root
        .querySelectorAll<HTMLFieldSetElement>(":scope fieldset")
        .forEach((set, i) => {
          // Only the sections of the form, not a group inside a section.
          if (set.parentElement?.closest("fieldset")) return;
          const legend = set.querySelector(":scope > legend");
          const text = legend?.textContent.trim();
          if (!text) return;
          set.id ||= `section-${String(i)}`;
          next.push({ id: set.id, label: text });
        });
      setEntries((old) =>
        JSON.stringify(old) === JSON.stringify(next) ? old : next,
      );
    };
    read();
    const observer = new MutationObserver(() => {
      frame ||= requestAnimationFrame(read);
    });
    observer.observe(root, { childList: true, subtree: true });
    return () => {
      observer.disconnect();
      if (frame) cancelAnimationFrame(frame);
    };
  }, [wide]);

  return (
    <div className={wide ? "section-layout wide" : "section-layout"}>
      <div className="section-main" ref={main}>
        {children}
      </div>
      {wide && entries.length > 1 ? (
        <nav className="section-index" aria-label={label}>
          <ul>
            {entries.map((e) => (
              <li key={e.id}>
                <button
                  type="button"
                  className="link"
                  onClick={() => {
                    document
                      .getElementById(e.id)
                      ?.scrollIntoView({ block: "start" });
                  }}
                >
                  {e.label}
                </button>
              </li>
            ))}
          </ul>
        </nav>
      ) : null}
    </div>
  );
}
