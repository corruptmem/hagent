/** The New machines page (TASK-261.2): the template repository that a new
 * machine agent starts from. One field that saves itself. */
import { useState } from "react";
import type { ScopedSettings } from "../../../api/types";
import { helpId } from "../../../components/helpProps";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import { has } from "../model";
import { SelfSaving, SettingCard } from "../parts";
import { usePatch } from "../usePatch";

const NAME = "default_template";

export function NewMachinesPage({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const [draft, setDraft] = useState<string | null>(null);
  if (!has(data, NAME)) return null;
  const builtIn = data.defaults[NAME] ?? "";
  const stored = data.settings[NAME] ?? null;
  const current = stored ?? builtIn;
  const value = draft ?? current;
  const send = (next: string | null) => {
    patch.mutate(
      { [NAME]: next },
      {
        onSuccess: () => {
          setDraft(null);
        },
      },
    );
  };
  return (
    <SettingCard
      title={SECTION.newMachines.title}
      help={SECTION.newMachines.intro}
    >
      <SelfSaving
        path={NAME}
        controlId={NAME}
        defaultText={builtIn}
        dirty={draft !== null && draft.trim() !== current}
        modified={stored !== null && stored !== builtIn}
        busy={patch.isPending}
        error={patch.error}
        onSave={() => {
          send(value.trim());
        }}
        onRevert={() => {
          send(null);
        }}
      >
        <input
          id={NAME}
          type="text"
          inputMode="url"
          autoComplete="off"
          autoCapitalize="off"
          spellCheck={false}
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
