/**
 * General > History (TASK-293.6): each change of the settings, and a restore
 * of the state before one. A restore never changes an API key.
 */
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, api } from "../../../api/client";
import {
  keys,
  settingsHistoryQuery,
  settingsNowQuery,
  settingsQuery,
} from "../../../api/queries";
import type { SettingsHistoryEntry } from "../../../api/types";
import { formatDate } from "../../../components/dateTime";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { Card, EmptyState, Loading } from "../../../components/ui";
import { HISTORY_TEXT as TEXT } from "../../../help";
import { Fields } from "../../../history/ComparisonView";
import { RestoreDialog } from "../../../history/RestoreDialog";
import {
  compareSettings,
  settingLabel,
  type SettingsState,
} from "../../../history/settingsChanges";

/** A restore of the keys does not exist. */
const isKeyChange = (entry: SettingsHistoryEntry) =>
  entry.action === "key_set" || entry.action === "key_delete";

/** The stored values that a restore of `entry` gives, for the settings of
 * now. */
function restored(
  now: SettingsState,
  entry: SettingsHistoryEntry,
): SettingsState {
  return Object.fromEntries(
    Object.keys(now).map((name) => [name, entry.before[name] ?? null]),
  );
}

export function History() {
  const history = useInfiniteQuery(settingsHistoryQuery());
  const settings = useQuery(settingsQuery()).data;
  const [open, setOpen] = useState<number | null>(null);
  const [restore, setRestore] = useState<SettingsHistoryEntry | null>(null);
  const entries = history.data?.pages.flat();
  return (
    <Card title="History">
      <ErrorMessage error={history.error} />
      {!entries ? (
        history.error ? null : (
          <Loading />
        )
      ) : entries.length === 0 ? (
        <EmptyState>{TEXT.noSettingsChange}</EmptyState>
      ) : (
        <ul className="machine-rows" aria-label="Settings changes">
          {entries.map((entry) => (
            <li key={entry.id}>
              <button
                type="button"
                className="history-row"
                aria-expanded={open === entry.id}
                onClick={() => {
                  setOpen(open === entry.id ? null : entry.id);
                }}
              >
                <span className="history-head">
                  <strong>{TEXT.actions[entry.action]}</strong>
                  <time className="meta" dateTime={entry.changed_at}>
                    {formatDate(entry.changed_at)}
                  </time>
                </span>
                <span className="meta">
                  {entry.names.map(settingLabel).join(", ")}
                  {" · "}
                  {TEXT.actors[entry.actor.kind]}
                </span>
              </button>
              {open === entry.id && settings && !isKeyChange(entry) ? (
                <div className="history-opened">
                  <Fields
                    found={compareSettings(
                      entry.before,
                      entry.after,
                      settings.defaults,
                    )}
                  />
                  <button
                    type="button"
                    onClick={() => {
                      setRestore(entry);
                    }}
                  >
                    {TEXT.restoreSettings}
                  </button>
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      )}
      {history.hasNextPage ? (
        <button
          type="button"
          disabled={history.isFetchingNextPage}
          onClick={() => {
            void history.fetchNextPage();
          }}
        >
          {TEXT.older}
        </button>
      ) : null}
      {restore ? (
        <RestoreSettings
          entry={restore}
          onClose={() => {
            setRestore(null);
          }}
        />
      ) : null}
    </Card>
  );
}

function RestoreSettings({
  entry,
  onClose,
}: {
  entry: SettingsHistoryEntry;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const query = useQuery(settingsNowQuery());
  const now = query.isFetchedAfterMount ? query.data : undefined;
  const [first, setFirst] = useState<number | null>(null);
  if (first === null && now) setFirst(now.baseId);
  const save = useMutation({
    mutationFn: (baseId: number) => api.restoreSettings(entry.id, baseId),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.settings });
      void client.invalidateQueries({ queryKey: keys.agents });
      onClose();
    },
    onError: (error) => {
      if (error instanceof ApiError && error.code === "settings_conflict")
        void client.invalidateQueries({ queryKey: keys.settings });
    },
  });
  const conflict =
    save.error instanceof ApiError && save.error.code === "settings_conflict";
  return (
    <RestoreDialog
      title={TEXT.restoreSettingsTitle}
      confirm={TEXT.restore}
      found={
        now
          ? compareSettings(
              now.settings,
              restored(now.settings, entry),
              now.defaults,
            )
          : null
      }
      aim={String(now?.baseId)}
      moved={
        conflict || (first !== null && now && now.baseId !== first)
          ? TEXT.movedSettings
          : null
      }
      error={(conflict ? null : save.error) ?? query.error}
      busy={save.isPending}
      onConfirm={() => {
        if (now) save.mutate(now.baseId);
      }}
      onClose={onClose}
    />
  );
}
