import { useQuery } from "@tanstack/react-query";
import { cacheLifetimesQuery } from "../../../api/queries";
import type { CacheLifetime, ScopedSettings } from "../../../api/types";
import { FormSection } from "../../../components/defaults";
import { Field } from "../../../components/fields";
import { fieldProps, helpId } from "../../../components/helpProps";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import { has, text } from "../model";
import { SettingsError } from "../SettingsForm";
import { usePatch } from "../usePatch";

const PATH = "default_cache_lifetime";

/** The default prompt cache lifetime of the agent type. The lifetime table
 * and its overrides have no UI (TASK-231.4): they are settings of the API
 * and the app options only. */
export function CacheLifetimeSetting({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const table = useQuery(cacheLifetimesQuery());
  if (!has(data, PATH)) return null;
  return (
    <FormSection
      legend={SECTION.cache.title}
      help={SECTION.cache.intro}
      paths={[PATH]}
    >
      <Field path={PATH} {...fieldProps(text(PATH))}>
        <select
          id={PATH}
          aria-describedby={helpId(PATH)}
          value={data.settings.default_cache_lifetime ?? ""}
          disabled={patch.isPending}
          aria-busy={patch.isPending}
          onChange={(e) => {
            patch.mutate({
              default_cache_lifetime: e.target.value
                ? (e.target.value as CacheLifetime)
                : null,
            });
          }}
        >
          <option value="">Provider default</option>
          {(table.data?.lifetimes ?? []).map((l) => (
            <option key={l.id} value={l.id}>
              {l.label}
            </option>
          ))}
        </select>
      </Field>
      <SettingsError error={patch.error} />
    </FormSection>
  );
}
