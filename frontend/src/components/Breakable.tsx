import { Fragment } from "react";

/**
 * A text with a break point (`<wbr>`) after each "." and "_". An entity
 * ID such as `sensor.hall_temperature` then breaks between its words at
 * a narrow width, not in the middle of a word (TASK-183).
 */
export function Breakable({ text }: { text: string }) {
  const parts = text.split(/(?<=[._])/);
  return (
    <>
      {parts.map((part, i) => (
        // The parts of one text never move, so the index is a stable key.
        <Fragment key={i}>
          {i > 0 ? <wbr /> : null}
          {part}
        </Fragment>
      ))}
    </>
  );
}
