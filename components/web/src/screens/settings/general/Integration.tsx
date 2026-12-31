import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { ScopedSettings } from "../../../api/types";
import {
  integrationApi,
  integrationKey,
  integrationQuery,
} from "../../../api/integration";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { ShownOnce } from "../../../components/ShownOnce";
import { Dialog, Loading, StatusChip } from "../../../components/ui";
import { INTEGRATION, SETTINGS_SECTIONS as SECTION } from "../../../help";
import { PlainSwitch, SettingCard } from "../parts";

/** General > System: the state of the integration in Home Assistant, a new
 * secret for it (TASK-293.15), and the true report times (TASK-303). */
export function Integration({ data }: { data: ScopedSettings }) {
  const state = useQuery(integrationQuery());
  const [open, setOpen] = useState(false);
  const reported = state.data?.last_reported;
  return (
    <SettingCard
      title={SECTION.integration.title}
      help={SECTION.integration.intro}
    >
      <ErrorMessage error={state.error} />
      {state.isPending ? <Loading /> : null}
      <div className="setting-control">
        {state.data ? (
          state.data.connections > 0 ? (
            <StatusChip tone="success">{INTEGRATION.connected}</StatusChip>
          ) : (
            <StatusChip tone="warning">{INTEGRATION.notConnected}</StatusChip>
          )
        ) : null}
        <button
          type="button"
          onClick={() => {
            setOpen(true);
          }}
        >
          {INTEGRATION.newSecret}…
        </button>
      </div>
      {state.data && state.data.connections > 0 ? (
        <>
          <p>
            {INTEGRATION.filesLabel}{" "}
            {INTEGRATION.filesState[state.data.config_files]}
          </p>
          {INTEGRATION.files[state.data.config_files] ? (
            <p>{INTEGRATION.files[state.data.config_files]}</p>
          ) : null}
        </>
      ) : null}
      <PlainSwitch data={data} name="true_last_reported" />
      {/* "off" is the state from before the save. */}
      {data.settings.true_last_reported && reported && reported !== "off" ? (
        <p role="status">{INTEGRATION.reported[reported]}</p>
      ) : null}
      {open ? (
        <NewSecretDialog
          onClose={() => {
            setOpen(false);
          }}
        />
      ) : null}
    </SettingCard>
  );
}

/** Ask first, then show the new secret one time. */
function NewSecretDialog({ onClose }: { onClose: () => void }) {
  const client = useQueryClient();
  const make = useMutation({
    mutationFn: integrationApi.newSecret,
    // The value stays only while this dialog is open.
    gcTime: 0,
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: integrationKey });
    },
  });
  if (make.data)
    return (
      <ShownOnce
        label={INTEGRATION.newSecret}
        note={INTEGRATION.once}
        value={make.data.secret}
        name={INTEGRATION.secret}
        onClose={onClose}
      />
    );
  return (
    <Dialog
      label={INTEGRATION.newSecret}
      // The app can have the secret already: a close would lose its value.
      onClose={() => {
        if (!make.isPending) onClose();
      }}
      actions={
        <>
          <button type="button" disabled={make.isPending} onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="danger"
            disabled={make.isPending}
            aria-busy={make.isPending}
            onClick={() => {
              make.mutate();
            }}
          >
            {INTEGRATION.make}
          </button>
        </>
      }
    >
      <p>{INTEGRATION.confirm}</p>
      <ErrorMessage error={make.error} />
    </Dialog>
  );
}
