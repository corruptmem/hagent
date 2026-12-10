import type { ReactNode } from "react";
import type { FieldText } from "../help";

/** The ID of the help text element of a field. Controls name it in `aria-describedby`. */
export function helpId(path: string): string {
  return `${path}-help`;
}

/** The help text of a field, with its example. */
export function helpContent(text: FieldText): ReactNode {
  return (
    <>
      {text.help}
      {text.example ? (
        <>
          {" "}
          Example: <code>{text.example}</code>.
        </>
      ) : null}
    </>
  );
}
