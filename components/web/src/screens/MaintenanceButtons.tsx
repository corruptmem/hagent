import { useState } from "react";
import { maintenanceApi, type Maintenance } from "../api/maintenance";
import { ErrorMessage } from "../components/ErrorMessage";
import { Dialog } from "../components/ui";
import { MAINTENANCE } from "../help";
import { useMaintenanceChange } from "./maintenance";

/** The button that ends the maintenance mode, with its question. */
export function EndButton({
  data,
  className,
}: {
  data: Maintenance;
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  const end = useMaintenanceChange(maintenanceApi.end);
  const close = () => {
    setOpen(false);
  };
  const count = data.current?.agents.filter((a) => a.starts_again).length ?? 0;
  return (
    <>
      <button
        type="button"
        className={className}
        onClick={() => {
          end.reset();
          setOpen(true);
        }}
      >
        {MAINTENANCE.end}
      </button>
      {open ? (
        <Dialog
          label={MAINTENANCE.endTitle}
          onClose={close}
          actions={
            <>
              <button type="button" onClick={close}>
                {MAINTENANCE.keep}
              </button>
              <button
                type="button"
                className="primary"
                disabled={end.isPending}
                aria-busy={end.isPending}
                onClick={() => {
                  end.mutate(undefined, { onSuccess: close });
                }}
              >
                {MAINTENANCE.end}
              </button>
            </>
          }
        >
          <p>{MAINTENANCE.endText(count)}</p>
          <ErrorMessage error={end.error} />
        </Dialog>
      ) : null}
    </>
  );
}

/** The button that cancels a planned shutdown. */
export function CancelButton({ className }: { className?: string }) {
  const cancel = useMaintenanceChange(maintenanceApi.cancel);
  return (
    <>
      <button
        type="button"
        className={className}
        disabled={cancel.isPending}
        aria-busy={cancel.isPending}
        onClick={() => {
          cancel.mutate();
        }}
      >
        {MAINTENANCE.cancel}
      </button>
      <ErrorMessage error={cancel.error} />
    </>
  );
}
