import type { OutputWrite } from "../../api/outputs";
import { attributesText } from "./format";

/** The state attributes of a write (TASK-152), as one short line. */
export function Attributes({ write }: { write: OutputWrite | null }) {
  const text = attributesText(write?.attributes);
  if (!text) return null;
  return (
    <div className="muted output-attributes" aria-label="Attributes">
      {text}
    </div>
  );
}
