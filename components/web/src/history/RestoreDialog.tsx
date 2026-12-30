/**
 * The confirmation of a restore (TASK-293.6). It compares the earlier state
 * with the state of now and names each permission that comes back.
 *
 * The confirm button is a `SettledButton`. A new comparison gives it a new
 * `aim`, so a press that was meant for the old one does nothing.
 */
import { ErrorMessage } from "../components/ErrorMessage";
import { Dialog, Loading } from "../components/ui";
import { SettledButton } from "../harnesses/machine/SettledButton";
import { HISTORY_TEXT as TEXT } from "../help";
import type { Comparison } from "./comparison";
import { Effects } from "./ComparisonView";

export function RestoreDialog({
  title,
  confirm,
  found,
  aim,
  moved,
  error,
  busy,
  onConfirm,
  onClose,
}: {
  title: string;
  confirm: string;
  /** Null while the state of now loads. */
  found: Comparison | null;
  /** Names the state of now that `found` shows. */
  aim: string;
  /** Says that the state changed while the dialog was open. */
  moved: string | null;
  error: unknown;
  busy: boolean;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const nothing = found !== null && !found.fields.length;
  return (
    <Dialog
      label={title}
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <SettledButton
            className="primary"
            aim={aim}
            disabled={!found || nothing || busy}
            aria-busy={busy}
            onPress={onConfirm}
          >
            {confirm}
          </SettledButton>
        </>
      }
    >
      {moved ? <p role="alert">{moved}</p> : null}
      <ErrorMessage error={error} />
      {!found ? (
        error ? null : (
          <Loading />
        )
      ) : nothing ? (
        <p>{TEXT.sameAsNow}</p>
      ) : (
        <Effects found={found} />
      )}
    </Dialog>
  );
}
