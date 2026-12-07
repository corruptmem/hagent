import { useRef, type ReactNode } from "react";
import { useModalFocus } from "./useModalFocus";

/**
 * A modal dialog in the HA style. It moves the focus into the dialog,
 * keeps the Tab key inside it, closes on Escape and gives the focus back
 * when it closes. Put the buttons in `actions`. The title defaults to
 * the label.
 */
export function Dialog({
  label,
  title,
  onClose,
  actions,
  children,
}: {
  label: string;
  title?: ReactNode;
  onClose: () => void;
  actions?: ReactNode;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const onKeyDown = useModalFocus(ref, onClose);

  return (
    <div className="dialog-scrim">
      <div
        ref={ref}
        className="dialog"
        role="dialog"
        aria-modal="true"
        aria-label={label}
        tabIndex={-1}
        onKeyDown={onKeyDown}
      >
        <h2 className="dialog-title">{title ?? label}</h2>
        <div className="dialog-content">{children}</div>
        {actions ? <div className="dialog-actions">{actions}</div> : null}
      </div>
    </div>
  );
}
