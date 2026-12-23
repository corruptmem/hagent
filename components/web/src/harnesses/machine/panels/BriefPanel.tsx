/**
 * The brief of the agent (TASK-210.23): the operator instructions of its
 * definition. `fieldDraft.ts` keeps the text that is not saved, and stops a
 * save over a brief that changed in another tab.
 */
import { useQuery } from "@tanstack/react-query";
import { useRef } from "react";
import { agentQuery, versionsQuery } from "../../../api/queries";
import type { Agent } from "../../../api/types";
import { formatDate } from "../../../components/dateTime";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { visible } from "../../../components/plainText";
import { Loading } from "../../../components/ui";
import { useFieldDraft } from "../fieldDraft";
import type { PanelProps } from "./registry";

export default function BriefPanel({ agentId }: PanelProps) {
  const agent = useQuery(agentQuery(agentId));
  if (agent.data) return <Brief agent={agent.data} />;
  if (agent.error) return <ErrorMessage error={agent.error} />;
  return <Loading />;
}

function Brief({ agent }: { agent: Agent }) {
  const box = useRef<HTMLTextAreaElement>(null);
  const brief = useFieldDraft(
    agent,
    "operator_instructions",
    (d) => d.operator_instructions ?? "",
    (d, text) => ({
      ...d,
      operator_instructions: text.trim() ? text : null,
    }),
  );
  const versions = useQuery(versionsQuery(agent.id));
  const at = versions.data?.find(
    (v) => v.version === agent.version,
  )?.created_at;
  const savedText = at
    ? `Saved ${formatDate(at, "dayMonth")} ${formatDate(at, "clock")} · version ${String(agent.version)}`
    : `Version ${String(agent.version)}`;
  // A button of the bar goes away or stops after its press.
  const focus = () => box.current?.focus();
  return (
    <form
      className="machine-brief"
      onSubmit={(e) => {
        e.preventDefault();
        if (!brief.dirty || brief.changed || brief.pending) return;
        focus();
        brief.save(brief.text);
      }}
    >
      <textarea
        ref={box}
        aria-label="Brief"
        value={brief.text}
        onChange={(e) => {
          brief.edit(e.target.value);
        }}
      />
      {brief.changed ? (
        <div className="machine-brief-changed">
          <p>
            There is a newer brief. Replace it with your text, or discard your
            text.
          </p>
          <details>
            <summary>Show the saved brief</summary>
            <pre>{visible(brief.saved) || "(empty)"}</pre>
          </details>
          <div className="machine-brief-answers">
            <button
              type="button"
              disabled={brief.pending}
              onClick={() => {
                focus();
                brief.save(brief.text, true);
              }}
            >
              Replace it with my text
            </button>
            <button
              type="button"
              disabled={brief.pending}
              onClick={() => {
                focus();
                brief.revert();
              }}
            >
              Discard my text
            </button>
          </div>
        </div>
      ) : null}
      <ErrorMessage error={brief.error} />
      <div className="machine-brief-bar">
        <span className="meta" role="status">
          {brief.pending
            ? "Saving…"
            : brief.changed
              ? "Not saved. The brief changed in another place."
              : brief.dirty
                ? "Not saved"
                : savedText}
        </span>
        <button
          type="button"
          disabled={!brief.dirty || brief.pending}
          onClick={() => {
            focus();
            brief.revert();
          }}
        >
          Revert
        </button>
        <button
          type="submit"
          className="primary"
          disabled={!brief.dirty || brief.changed || brief.pending}
          aria-busy={brief.pending}
        >
          Save
        </button>
      </div>
    </form>
  );
}
