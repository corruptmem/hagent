import { useState } from "react";
import { helpId } from "../../../components/helpProps";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import type { ScopedSettings } from "../../../api/types";
import { has, hasAny } from "../model";
import { SelfSaving, SettingCard } from "../parts";
import { usePatch } from "../usePatch";
import { CacheLifetimeSetting } from "./CacheLifetime";

// The review prompt was a setting of the pipeline harness only (removed in
// TASK-255.3).
type SettingPrompt = "summary_instructions";
const PROMPTS: readonly SettingPrompt[] = ["summary_instructions"];

/** The wake-up note (of conversation triggers without instructions), the
 * summary instructions (task-26) and the prompt cache. */
export function PromptsPage({ data }: { data: ScopedSettings }) {
  return (
    <>
      {hasAny(data, PROMPTS) ? (
        <SettingCard title={SECTION.prompts.title} help={SECTION.prompts.intro}>
          {PROMPTS.filter((name) => has(data, name)).map((name) => (
            <PromptSetting key={name} data={data} name={name} />
          ))}
        </SettingCard>
      ) : null}
      {has(data, "default_cache_lifetime") ? (
        <CacheLifetimeSetting data={data} />
      ) : null}
    </>
  );
}

/** A prompt text that saves itself. The field shows the text in use. An
 * empty text, and the built-in text, store no text: the agents then get
 * the built-in text, also after an app update changes it. */
function PromptSetting({
  data,
  name,
}: {
  data: ScopedSettings;
  name: SettingPrompt;
}) {
  const patch = usePatch();
  const [draft, setDraft] = useState<string | null>(null);
  const stored = data.settings[name];
  const builtIn = data.defaults[name] ?? "";
  const current = stored ?? builtIn;
  const value = draft ?? current;
  const send = (next: string | null) => {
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
      defaultText="the built-in text"
      dirty={value !== current}
      modified={stored !== null}
      busy={patch.isPending}
      error={patch.error}
      onSave={() => {
        send(value.trim() && value !== builtIn ? value : null);
      }}
      onRevert={() => {
        send(null);
      }}
    >
      <textarea
        id={name}
        rows={9}
        aria-describedby={helpId(name)}
        value={value}
        readOnly={patch.isPending}
        onChange={(e) => {
          setDraft(e.target.value);
        }}
      />
    </SelfSaving>
  );
}
