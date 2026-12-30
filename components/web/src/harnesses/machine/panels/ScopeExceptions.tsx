import { useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";
import { haCatalogQuery } from "../../../api/machinePermissions";
import type { HaExceptions } from "../../../api/types";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { Dialog, Icon } from "../../../components/ui";
import {
  changeException,
  EXCEPTION_KINDS,
  kindOf,
  type Access,
} from "../haAccess";
import type { Saving } from "./PermissionsPanel";

type Picker = "name" | "devices" | "labels";
const LABELS = {
  name: "Entity ID or domain",
  devices: "Device ID",
  labels: "Label ID",
};
const SUGGESTIONS = 50;

/** Both Add and Except use the same HA catalogue and accept a typed ID. */
export function TargetPicker({
  kind = "name",
  text,
  onText,
}: {
  kind?: Picker;
  text: string;
  onText: (text: string) => void;
}) {
  const list = useId();
  const { data, error } = useQuery(haCatalogQuery());
  const query = text.trim().toLowerCase();
  const entries = !data
    ? []
    : kind === "name"
      ? [
          ...data.domains.map((id) => ({ id, name: "" })),
          ...data.entities.map((e) => ({ id: e.entity_id, name: e.name })),
        ]
      : data[kind];
  const suggestions = entries
    .filter(
      ({ id, name }) =>
        id.toLowerCase().includes(query) || name.toLowerCase().includes(query),
    )
    .slice(0, SUGGESTIONS);
  return (
    <>
      <input
        aria-label={LABELS[kind]}
        placeholder={kind === "name" ? "light.hall or light" : LABELS[kind]}
        list={list}
        value={text}
        autoFocus
        onChange={(e) => {
          onText(e.target.value);
        }}
      />
      <datalist id={list}>
        {suggestions.map(({ id, name }) => (
          <option key={id} value={id}>
            {nameText(name, 80)}
          </option>
        ))}
      </datalist>
      <ErrorMessage error={error} />
    </>
  );
}

type Rule = { kind: keyof HaExceptions; name: string };

export function ExceptionButton({
  access,
  rules,
  saving,
  target,
}: {
  access: Access;
  rules: HaExceptions | undefined;
  saving: Saving;
  target?: string;
}) {
  const [open, setOpen] = useState(false);
  const [picker, setPicker] = useState<Picker>("name");
  const [text, setText] = useState("");
  const [removing, setRemoving] = useState<Rule | null>(null);
  const label = access === "read" ? "Read" : "Control";
  const close = () => {
    setOpen(false);
    setText("");
    setPicker("name");
    setRemoving(null);
  };
  const busy = saving.busy !== null;
  const save = async ({ kind, name }: Rule, remove: boolean) => {
    const done = await saving.save("ha exception", (d) =>
      changeException(d, access, kind, name, remove),
    );
    if (done) close();
  };
  const name = text.trim();
  const kind = picker === "name" ? kindOf(name) : picker;
  const duplicate = kind && rules?.[kind]?.includes(name);
  const entries = !open
    ? []
    : EXCEPTION_KINDS.flatMap((kind) =>
        (rules?.[kind] ?? []).map((name) => ({ kind, name })),
      );
  return (
    <>
      <button
        className="small"
        type="button"
        disabled={busy}
        aria-label={
          target ? `Exceptions for ${target}` : `Edit ${label} exceptions`
        }
        onClick={() => {
          setOpen(true);
        }}
      >
        {target ? "Except…" : "Edit"}
      </button>
      {open ? (
        <Dialog
          label={`${label} exceptions`}
          onClose={close}
          actions={
            <>
              <button type="button" onClick={close}>
                Cancel
              </button>
              {removing ? (
                <button
                  type="button"
                  className="primary"
                  disabled={busy}
                  onClick={() => void save(removing, true)}
                >
                  Restore access
                </button>
              ) : null}
            </>
          }
        >
          <div className="machine-exceptions">
            {removing ? (
              <p>
                Remove the exception for <strong>{removing.name}</strong>? This
                can restore{" "}
                {access === "read"
                  ? "Read and Control"
                  : "Control and the Read it gives"}{" "}
                through any matching target.
              </p>
            ) : (
              <>
                <p>
                  These rules apply to all {label} targets.{" "}
                  {access === "read"
                    ? "A Read exception also blocks Control and inputs."
                    : "A separate Read target or input can still give Read."}
                </p>
                <form
                  className="machine-permission-form"
                  onSubmit={(e) => {
                    e.preventDefault();
                    if (kind && name && !duplicate && !busy)
                      void save({ kind, name }, false);
                  }}
                >
                  <select
                    aria-label="Exception type"
                    value={picker}
                    onChange={(e) => {
                      setPicker(e.target.value as Picker);
                      setText("");
                    }}
                  >
                    <option value="name">Entity or domain</option>
                    <option value="devices">Device</option>
                    <option value="labels">Label</option>
                  </select>
                  <TargetPicker kind={picker} text={text} onText={setText} />
                  <button
                    className="primary"
                    type="submit"
                    disabled={!kind || !name || Boolean(duplicate) || busy}
                  >
                    Add exception
                  </button>
                </form>
                {duplicate ? (
                  <p role="status">This exception already exists.</p>
                ) : null}
                {entries.length ? (
                  <ul className="machine-permission-rows">
                    {entries.map((rule) => (
                      <li
                        key={rule.kind + " " + rule.name}
                        className="machine-permission-row"
                      >
                        <span className="machine-permission-name">
                          <span className="machine-permission-kind">
                            {rule.kind}
                          </span>
                          <code>{rule.name}</code>
                        </span>
                        <button
                          type="button"
                          className="ghost icon-only machine-skill-bin"
                          aria-label={`Remove exception ${rule.name}`}
                          disabled={busy}
                          onClick={() => {
                            setRemoving(rule);
                          }}
                        >
                          <Icon name="trash" size={15} />
                        </button>
                      </li>
                    ))}
                  </ul>
                ) : null}
              </>
            )}
            <ErrorMessage error={saving.error} />
          </div>
        </Dialog>
      ) : null}
    </>
  );
}
