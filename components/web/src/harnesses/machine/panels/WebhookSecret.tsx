/**
 * The secret of a webhook port on /status (TASK-293.17). The app makes the
 * secret. It shows only in the answer to "Make the secret", so the panel keeps
 * it in memory until the operator closes it.
 */
import { useId, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  machineStateKey,
  setPortOptIn,
  type HookSecret,
  type MachinePort,
} from "../../../api/machineState";
import { CopyText } from "../../../components/CopyText";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";

/** The usual header of each way. */
const HEADERS: Record<HookSecret["way"], string> = {
  header: "Authorization",
  hmac: "X-Hub-Signature-256",
};

function wayText({ way, header }: HookSecret): string {
  return way === "header"
    ? `A call needs the secret in the header ${header}.`
    : `A call needs the HMAC-SHA256 of its body in the header ${header}.`;
}

export function WebhookSecret({
  agentId,
  port,
}: {
  agentId: string;
  port: MachinePort;
}) {
  const client = useQueryClient();
  const id = useId();
  const [form, setForm] = useState<HookSecret | null>(null);
  const change = useMutation({
    mutationFn: (secret: HookSecret | null) =>
      setPortOptIn(agentId, port, port.state === "active", secret),
    onSuccess: () => {
      setForm(null);
    },
    onSettled: async () => {
      await client.invalidateQueries({ queryKey: machineStateKey(agentId) });
    },
  });
  const now = port.secret ?? null;
  const value = change.data?.secret?.value;
  const name = nameText(port.name, 80);
  return (
    <div
      className="machine-webhook-secret"
      role="group"
      aria-label={`Secret of ${name}`}
    >
      <p className="meta">
        {now
          ? wayText(now)
          : "No secret: the app takes each call that reaches the address."}
      </p>
      {value ? (
        <>
          <p>Copy the secret now. The app does not show it again.</p>
          <CopyText text={value} name={`the secret of ${name}`} />
          <button
            type="button"
            className="small"
            onClick={() => {
              change.reset();
            }}
          >
            Done
          </button>
        </>
      ) : form ? (
        <form
          className="machine-permission-form"
          onSubmit={(e) => {
            e.preventDefault();
            change.mutate({ ...form, header: form.header.trim() });
          }}
        >
          <label htmlFor={`${id}-way`}>The call sends</label>
          <select
            id={`${id}-way`}
            value={form.way}
            onChange={(e) => {
              const way = e.target.value as HookSecret["way"];
              setForm({ way, header: HEADERS[way] });
            }}
          >
            <option value="header">the secret</option>
            <option value="hmac">an HMAC-SHA256 signature of the body</option>
          </select>
          <label htmlFor={`${id}-header`}>in the header</label>
          <input
            id={`${id}-header`}
            value={form.header}
            maxLength={64}
            onChange={(e) => {
              setForm({ ...form, header: e.target.value });
            }}
          />
          <button
            type="submit"
            disabled={!form.header.trim() || change.isPending}
          >
            Make the secret
          </button>
          <button
            type="button"
            className="ghost"
            onClick={() => {
              setForm(null);
              change.reset();
            }}
          >
            Cancel
          </button>
          {now ? (
            <p className="meta">The secret of now stops at once.</p>
          ) : null}
        </form>
      ) : (
        <>
          <button
            type="button"
            className="small"
            disabled={change.isPending}
            onClick={() => {
              setForm(now ?? { way: "header", header: HEADERS.header });
            }}
          >
            {now ? "New secret" : "Add a secret"}
          </button>
          {now ? (
            <button
              type="button"
              className="small ghost"
              disabled={change.isPending}
              onClick={() => {
                change.mutate(null);
              }}
            >
              Remove the secret
            </button>
          ) : null}
        </>
      )}
      <ErrorMessage error={change.error} />
    </div>
  );
}
