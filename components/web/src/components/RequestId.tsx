import { useState } from "react";
import { NOTES } from "../help";

/**
 * The provider request ID of a failed provider request (TASK-91), with a
 * button that copies it. Nothing when there is no ID.
 */
export function RequestId({ id }: { id: string | null | undefined }) {
  const [copy, setCopy] = useState<"idle" | "copied" | "failed">("idle");
  if (!id) return null;
  const copyId = async () => {
    try {
      await navigator.clipboard.writeText(id);
      setCopy("copied");
    } catch {
      setCopy("failed");
    }
  };
  return (
    <span className="request-id" title={NOTES.requestIdHelp}>
      {NOTES.requestId}: <code>{id}</code>{" "}
      <button
        type="button"
        className="small"
        aria-label={`Copy ${NOTES.requestId.toLowerCase()}`}
        onClick={() => void copyId()}
      >
        Copy
      </button>
      <span role="status" className="help">
        {copy === "copied" ? NOTES.requestIdCopied : null}
        {copy === "failed" ? NOTES.requestIdCopyFailed : null}
      </span>
    </span>
  );
}
