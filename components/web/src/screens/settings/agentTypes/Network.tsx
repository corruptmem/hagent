/** The Network page of machine agents: the standard list of developer hosts
 * (TASK-321) and the networks that the egress proxy also refuses (TASK-210.40).
 * Each field saves itself. */
import { useState } from "react";
import type { ScopedSettings } from "../../../api/types";
import { helpId } from "../../../components/helpProps";
import {
  SETTINGS_SECTIONS as SECTION,
  STANDARD_HOSTS_TEXT,
} from "../../../help";
import { has } from "../model";
import { SelfSaving, SettingCard } from "../parts";
import { usePatch } from "../usePatch";

type Name = "egress_standard_hosts" | "egress_refused_networks";

/** The entries of a text: one for each line or comma. */
function entries(value: string): string[] {
  return value
    .split(/[\n,]/)
    .map((line) => line.trim())
    .filter((line) => line !== "");
}

export function NetworkPage({ data }: { data: ScopedSettings }) {
  return (
    <SettingCard title={SECTION.network.title} help={SECTION.network.intro}>
      <ListField
        data={data}
        name="egress_standard_hosts"
        defaultText="the built-in list"
        rows={12}
        placeholder="pypi.org:443"
        source={STANDARD_HOSTS_TEXT.source}
      />
      <ListField
        data={data}
        name="egress_refused_networks"
        defaultText="none"
        rows={4}
        placeholder={"203.0.113.7/32\n2001:db8:1::/48"}
      />
    </SettingCard>
  );
}

/** A list with one entry on each line. A save stores the list, also when it equals
 * the default. Only "Revert to default" stores null, so a later default applies. */
function ListField({
  data,
  name,
  defaultText,
  rows,
  placeholder,
  source,
}: {
  data: ScopedSettings;
  name: Name;
  defaultText: string;
  rows: number;
  placeholder: string;
  /** Says if the field shows the default or a stored list. */
  source?: { default: string; stored: string };
}) {
  const patch = usePatch();
  const [draft, setDraft] = useState<string | null>(null);
  if (!has(data, name)) return null;
  const normal = (data.defaults[name] ?? []).join("\n");
  const current = data.settings[name]?.join("\n") ?? normal;
  const value = draft ?? current;
  const send = (next: string[] | null) => {
    patch.mutate(
      { [name]: next },
      {
        onSuccess: () => {
          setDraft(null);
        },
      },
    );
  };
  return (
    <SelfSaving
      path={name}
      controlId={name}
      defaultText={defaultText}
      dirty={draft !== null && entries(draft).join("\n") !== current}
      modified={data.settings[name] != null}
      busy={patch.isPending}
      error={patch.error}
      onSave={() => {
        send(entries(value));
      }}
      onRevert={() => {
        send(null);
      }}
    >
      <textarea
        id={name}
        rows={rows}
        spellCheck={false}
        autoCapitalize="off"
        autoCorrect="off"
        placeholder={placeholder}
        aria-describedby={helpId(name)}
        value={value}
        readOnly={patch.isPending}
        onChange={(e) => {
          setDraft(e.target.value);
        }}
      />
      {source ? (
        <span className="meta">
          {data.settings[name] == null ? source.default : source.stored}
        </span>
      ) : null}
    </SelfSaving>
  );
}
