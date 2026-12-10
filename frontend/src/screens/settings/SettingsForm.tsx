import { useMutation, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { ApiError, api } from "../../api/client";
import type { ScopedSettings, SettingValues } from "../../api/types";
import { DefaultsProvider } from "../../components/defaults";
import { sameValue } from "../../components/defaultsContext";
import { ErrorMessage } from "../../components/ErrorMessage";
import { effective, formatSetting, markDefaults } from "./model";
import { scopedChanges, storedName } from "./scopes";
import { settingsSaved } from "./usePatch";

/**
 * The defaults context of the pages of an agent type. A field reset sends `null`
 * for each setting that returns fully to its default, and the new value
 * for a setting that keeps other changed parts.
 */
export function SettingsDefaults({
  data,
  children,
}: {
  data: ScopedSettings;
  children: ReactNode;
}) {
  const client = useQueryClient();
  const reset = useMutation({
    mutationFn: async (next: SettingValues) => {
      const names = data.names.filter(
        (n) => !sameValue(next[n], effective(data)[n]),
      );
      const marks = markDefaults(data);
      const whole = names.filter((n) => sameValue(next[n], marks[n]));
      if (whole.length === names.length) {
        return api.resetSettings({
          settings: names.map((n) => storedName(data.scope, n)),
        });
      }
      return api.patchSettings(
        scopedChanges(
          data,
          Object.fromEntries(
            names.map((n) => [n, whole.includes(n) ? null : next[n]]),
          ),
        ),
      );
    },
    onSuccess: async (result) => {
      await settingsSaved(client, result);
    },
  });
  return (
    <DefaultsProvider
      source={{
        values: effective(data),
        defaults: markDefaults(data),
        apply: async (_paths, next) => {
          await reset.mutateAsync(next as SettingValues);
        },
        format: formatSetting,
        busy: reset.isPending,
      }}
    >
      {children}
    </DefaultsProvider>
  );
}

/** An error, with the field list of `settings_invalid`. */
export function SettingsError({ error }: { error: unknown }) {
  if (
    error instanceof ApiError &&
    error.code === "settings_invalid" &&
    Array.isArray(error.details)
  ) {
    const details = error.details as { loc: unknown[]; msg: string }[];
    return (
      <div className="error-box" role="alert">
        <p>The settings are not valid:</p>
        <ul>
          {details.map((d, i) => (
            <li key={i}>
              <code>{d.loc.join(".")}</code>: {d.msg}
            </li>
          ))}
        </ul>
      </div>
    );
  }
  return <ErrorMessage error={error} />;
}
