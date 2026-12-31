/**
 * The settings of the template of a machine agent (TASK-297.1): what the image of
 * the agent offers. A pick saves at once. A text and a number have a Save button.
 */
import { useQuery } from "@tanstack/react-query";
import type { ImageManifest, TemplateSetting } from "../../../api/machineNew";
import { agentQuery } from "../../../api/queries";
import type { Agent } from "../../../api/types";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { EmptyState, Icon, Loading } from "../../../components/ui";
import { TEMPLATE_TEXT as TEXT } from "../../../help";
import { useFieldDraft } from "../fieldDraft";
import { PickControl, SettingRow } from "../TemplateOptions";
import {
  NO_CHOICES,
  changeChoices,
  choiceLabels,
  choiceOf,
  numberProblem,
  typedValue,
  valueOf,
  withValue,
  isPick,
  settingNote,
} from "../templateChoices";
import { imageQuery } from "../imageQuery";
import { useSave, type Saving } from "../useSave";
import type { PanelProps } from "./registry";

export default function SettingsPanel({ agentId }: PanelProps) {
  const agent = useQuery(agentQuery(agentId));
  const image = useQuery(imageQuery(agentId));
  const saving = useSave(agentId);
  const error = agent.error ?? image.error;
  if (!agent.data || !image.data)
    return error ? <ErrorMessage error={error} /> : <Loading />;
  const manifest = image.data.image?.manifest;
  if (!manifest?.settings.length)
    return <EmptyState>{TEXT.noSettings}</EmptyState>;
  return (
    <div className="machine-template-settings">
      <p className="meta">{TEXT.from(nameText(manifest.name, 100))}</p>
      <ErrorMessage error={saving.error} labels={choiceLabels(manifest)} />
      <ul className="template-settings" aria-label={TEXT.settings}>
        {manifest.settings.map((setting) =>
          isPick(setting) ? (
            <PickRow
              key={setting.key}
              agent={agent.data}
              manifest={manifest}
              setting={setting}
              saving={saving}
            />
          ) : (
            <TypeRow
              key={setting.key}
              agent={agent.data}
              manifest={manifest}
              setting={setting}
            />
          ),
        )}
      </ul>
    </div>
  );
}

interface RowProps<S extends TemplateSetting = TemplateSetting> {
  agent: Agent;
  manifest: ImageManifest;
  setting: S;
}

function PickRow({
  agent,
  manifest,
  setting,
  saving,
}: RowProps<Parameters<typeof PickControl>[0]["setting"]> & {
  saving: Saving;
}) {
  const value = valueOf(
    setting,
    agent.definition.machine.template ?? NO_CHOICES,
  );
  return (
    <SettingRow
      setting={setting}
      note={settingNote(setting, value)}
      busy={saving.busy === setting.key}
    >
      {(ids) => (
        <PickControl
          {...ids}
          setting={setting}
          value={value}
          disabled={saving.busy !== null}
          onPick={(next) => {
            void saving.save(
              setting.key,
              changeChoices(manifest, (c) => withValue(c, setting.key, next)),
            );
          }}
        />
      )}
    </SettingRow>
  );
}

function TypeRow({ agent, manifest, setting }: RowProps) {
  // "" is no choice: the field shows the default as its placeholder.
  const field = useFieldDraft(
    agent,
    `machine.template.settings.${setting.key}`,
    (d) => {
      const own = choiceOf(setting, d.machine.template ?? NO_CHOICES);
      return own === undefined || own === null ? "" : String(own);
    },
    (d, text) =>
      changeChoices(manifest, (c) =>
        withValue(c, setting.key, typedValue(setting, text)),
      )(d),
  );
  const problem = numberProblem(setting, field.text);
  return (
    <SettingRow
      setting={setting}
      note={problem ?? settingNote(setting, null)}
      busy={field.pending}
    >
      {(ids) => (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (!field.dirty || field.pending || problem) return;
            field.save(field.text, field.changed);
          }}
        >
          <div className="template-setting-row">
            <input
              {...ids}
              type={setting.type === "number" ? "number" : "text"}
              step={setting.type === "number" ? "any" : undefined}
              maxLength={setting.type === "number" ? undefined : 1000}
              autoComplete="off"
              placeholder={
                setting.default === null ? "" : String(setting.default)
              }
              aria-invalid={problem !== null}
              value={field.text}
              onChange={(e) => {
                field.edit(e.target.value);
              }}
              onBlur={() => {
                field.leave();
              }}
            />
            {field.dirty ? (
              <button
                type="button"
                className="ghost icon-only"
                aria-label={`Revert ${nameText(setting.label, 100)}`}
                title="Revert"
                disabled={field.pending}
                onClick={field.revert}
              >
                <Icon name="revert" size={15} />
              </button>
            ) : null}
            <button
              type="submit"
              className={field.dirty ? "primary" : undefined}
              aria-label={`Save ${nameText(setting.label, 100)}`}
              disabled={!field.dirty || field.pending || problem !== null}
              aria-busy={field.pending}
            >
              Save
            </button>
          </div>
          <p className="meta machine-limit-said" role="status">
            {field.pending
              ? "Saving…"
              : field.changed
                ? TEXT.changed(field.saved)
                : field.done
                  ? "Saved"
                  : ""}
          </p>
          <ErrorMessage error={field.error} labels={choiceLabels(manifest)} />
        </form>
      )}
    </SettingRow>
  );
}
