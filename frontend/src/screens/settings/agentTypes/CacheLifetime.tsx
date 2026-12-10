import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { cacheLifetimesQuery } from "../../../api/queries";
import type { CacheLifetime, ScopedSettings } from "../../../api/types";
import { helpId } from "../../../components/helpProps";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import { SelfSaving, SettingCard } from "../parts";
import { usePatch } from "../usePatch";

const PATH = "default_cache_lifetime";

/** The default prompt cache lifetime of the agent type. The lifetime table
 * and its overrides have no UI (TASK-231.4): they are settings of the API
 * and the app options only. */
export function CacheLifetimeSetting({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const table = useQuery(cacheLifetimesQuery());
  const [draft, setDraft] = useState<CacheLifetime | "" | null>(null);
  const lifetimes = table.data?.lifetimes ?? [];
  const stored = data.settings.default_cache_lifetime;
  const defaultValue = data.defaults.default_cache_lifetime;
  const current = stored ?? defaultValue ?? "";
  const value = draft ?? current;
  const label = (id: CacheLifetime | null) =>
    id === null
      ? "provider default"
      : (lifetimes.find((l) => l.id === id)?.label ?? id);
  const send = (next: CacheLifetime | null) => {
    patch.mutate(
      { default_cache_lifetime: next },
      {
        onSuccess: () => {
          setDraft(null);
        },
      },
    );
  };
  return (
    <SettingCard title={SECTION.cache.title} help={SECTION.cache.intro}>
      <SelfSaving
        path={PATH}
        controlId={PATH}
        defaultText={label(defaultValue)}
        dirty={value !== current}
        modified={stored !== null && stored !== defaultValue}
        busy={patch.isPending}
        error={patch.error}
        inline
        onSave={() => {
          send(value && value !== defaultValue ? value : null);
        }}
        onRevert={() => {
          send(null);
        }}
      >
        <select
          id={PATH}
          aria-describedby={helpId(PATH)}
          value={value}
          disabled={patch.isPending}
          onChange={(e) => {
            setDraft(e.target.value as CacheLifetime | "");
          }}
        >
          {/* With a default in the app options, no stored value means the
              provider default. */}
          {defaultValue ? null : <option value="">Provider default</option>}
          {/* The stored value shows also before the table loads. */}
          {value && !lifetimes.some((l) => l.id === value) ? (
            <option value={value}>{value}</option>
          ) : null}
          {lifetimes.map((l) => (
            <option key={l.id} value={l.id}>
              {l.label}
            </option>
          ))}
        </select>
      </SelfSaving>
    </SettingCard>
  );
}
