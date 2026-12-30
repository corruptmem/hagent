import { useEffect, useRef } from "react";
import { CopyText } from "./CopyText";
import { Dialog } from "./ui";

/** A secret value that the UI shows one time. Only "Done" closes it: Escape
 * would lose it. */
export function ShownOnce({
  label,
  note,
  value,
  name,
  onClose,
}: {
  label: string;
  note: string;
  value: string;
  /** What the button copies, for a screen reader. */
  name: string;
  onClose: () => void;
}) {
  const copy = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    copy.current?.focus();
  }, []);
  return (
    <Dialog
      label={label}
      onClose={() => undefined}
      actions={
        <button type="button" className="primary" onClick={onClose}>
          Done
        </button>
      }
    >
      <p>{note}</p>
      <CopyText text={value} name={name} button={copy} />
    </Dialog>
  );
}
