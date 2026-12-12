/** The Network page of machine agents (TASK-210.40): the networks that the
 * egress proxy also refuses. One field that saves itself. */
import { useState } from "react";
import type { ScopedSettings } from "../../../api/types";
import { helpId } from "../../../components/helpProps";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import { has } from "../model";
import { SelfSaving, SettingCard } from "../parts";
import { usePatch } from "../usePatch";

const NAME = "egress_refused_networks";

/** The networks of a text: one for each line or comma. */
function networkList(value: string): string[] {
  return value
    .split(/[\n,]/)
    .map((line) => line.trim())
    .filter((line) => line !== "");
}

export function NetworkPage({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const [draft, setDraft] = useState<string | null>(null);
  if (!has(data, NAME)) return null;
  const stored = data.settings[NAME] ?? null;
  const current = (stored ?? []).join("\n");
  const value = draft ?? current;
  const send = (next: string[] | null) => {
    patch.mutate(
      { [NAME]: next?.length ? next : null },
      {
        onSuccess: () => {
          setDraft(null);
        },
      },
    );
  };
  return (
    <SettingCard title={SECTION.network.title} help={SECTION.network.intro}>
      <SelfSaving
        path={NAME}
        controlId={NAME}
        defaultText="none"
        dirty={draft !== null && networkList(draft).join("\n") !== current}
        modified={stored !== null && stored.length > 0}
        busy={patch.isPending}
        error={patch.error}
        onSave={() => {
          send(networkList(value));
        }}
        onRevert={() => {
          send(null);
        }}
      >
        <textarea
          id={NAME}
          rows={4}
          spellCheck={false}
          autoCapitalize="off"
          autoCorrect="off"
          placeholder={"203.0.113.7/32\n2001:db8:1::/48"}
          aria-describedby={helpId(NAME)}
          value={value}
          readOnly={patch.isPending}
          onChange={(e) => {
            setDraft(e.target.value);
          }}
        />
      </SelfSaving>
    </SettingCard>
  );
}
