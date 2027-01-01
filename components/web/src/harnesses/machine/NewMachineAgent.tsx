import { useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";
import {
  machineNewApi,
  machineNewKeys,
  type ImageCheck,
  type ImageManifest,
  type TemplateSetting,
  type MachineNew,
} from "../../api/machineNew";
import { ApiError } from "../../api/client";
import { skillsQuery } from "../../api/queries";
import type { AgentDefinition } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { nameText } from "../../components/plainText";
import { SkillFinder } from "../../components/skills/SkillFinder";
import { sourceLabel } from "../../components/skills/skillSource";
import { Loading } from "../../components/ui";
import type { MachineTemplate } from "../../api/types";
import {
  NEW_AGENT_TEXT,
  NEW_MACHINE_FIELD_LABELS,
  NEW_MACHINE_TEXT as TEXT,
  STANDARD_HOSTS_TEXT,
  TEMPLATE_TEXT,
} from "../../help";
import { BriefGuide } from "../BriefGuide";
import { NewAgentForm } from "../NewAgentForm";
import type { NewAgentProps } from "../registry";
import { StandardHosts } from "./StandardHosts";
import { PickControl, SettingRow, TemplateSkills } from "./TemplateOptions";
import {
  NO_CHOICES,
  choiceLabels,
  choiceOf,
  inputOf,
  numberProblem,
  onlyChosen,
  typedValue,
  valueOf,
  withSkill,
  withValue,
  isPick,
  settingNote,
  skillTitle,
} from "./templateChoices";
import "./newMachine.css";

/** The text values of the limit inputs. */
interface LimitDraft {
  daily_usd: string;
  memory_mib: string;
  cpus: string;
  disk_gib: string;
}

/** A number of an input, or null for an empty or bad value. */
function numberOf(text: string): number | null {
  if (!text.trim()) return null;
  const value = Number(text);
  return Number.isFinite(value) ? value : null;
}

/**
 * The creation screen of a machine agent (TASK-210.3, TASK-264.2): the
 * name, the brief, the image, the skills, the settings of the template
 * (TASK-297.1) and the limits. The page shows the
 * release and the hash of the image before Create. The create names that
 * hash, and the app refuses another one.
 */
export default function NewMachineAgent({ kind }: NewAgentProps) {
  const info = useQuery({
    queryKey: machineNewKeys.defaults,
    queryFn: machineNewApi.defaults,
  });
  const [brief, setBrief] = useState("");
  // The text of the address field, and the address of the last check. Null:
  // the default image.
  const [typed, setTyped] = useState<string | null>(null);
  const [asked, setAsked] = useState<string | null>(null);
  const [customSkills, setCustomSkills] = useState(false);
  const [chosen, setChosen] = useState<readonly string[] | null>(null);
  const [template, setTemplate] = useState<{
    image: string;
    draft: TemplateDraft;
  } | null>(null);
  const [customLimits, setCustomLimits] = useState(false);
  const [limits, setLimits] = useState<LimitDraft | null>(null);
  const [standard, setStandard] = useState(true);
  const briefId = useId();

  const defaultImage = info.data?.image ?? "";
  const address = asked ?? defaultImage;
  const check = useQuery({
    queryKey: machineNewKeys.check(address),
    queryFn: () => machineNewApi.check(address),
    enabled: address !== "",
    retry: false,
    refetchOnWindowFocus: false,
  });

  if (info.error) return <ErrorMessage error={info.error} />;
  if (!info.data) return <Loading />;
  const data = info.data;
  const defaults = data.skills.map((s) => s.name);
  const names = chosen ?? defaults;
  const draft = limits ?? draftOf(data);
  const url = (typed ?? defaultImage).trim();
  // An edit of the address after the check needs a new check.
  const image =
    url === address && !check.isFetching && !check.error
      ? (check.data ?? null)
      : null;
  // The choices and the open groups belong to one image, so the page always shows
  // what it sends. Another image starts with its defaults. A new check of the same
  // image keeps both.
  const manifest = image?.manifest ?? null;
  const imageId = image
    ? `${image.sha256} ${String(image.manifest_sha256)}`
    : "";
  const templateDraft =
    template?.image === imageId ? template.draft : NO_TEMPLATE_DRAFT;
  const runCheck = () => {
    if (!url) return;
    if (url === address) void check.refetch();
    else setAsked(url);
  };

  const fields = (d: AgentDefinition): Partial<AgentDefinition> => {
    const custom = customLimits
      ? {
          memory_mib: numberOf(draft.memory_mib),
          cpus: numberOf(draft.cpus),
          disk_gib: numberOf(draft.disk_gib),
        }
      : null;
    return {
      operator_instructions: brief.trim() ? brief : null,
      skills: names.map((name) => ({ name, version: null })),
      budget: {
        ...d.budget,
        daily_usd: customLimits
          ? numberOf(draft.daily_usd)
          : data.limits.daily_usd,
      },
      machine: {
        ...d.machine,
        ...(custom ? { limits: custom } : {}),
        egress_standard: standard,
        ...(manifest
          ? { template: onlyChosen(manifest, templateDraft.choices) }
          : {}),
      },
    };
  };

  return (
    <NewAgentForm
      kind={kind}
      fields={fields}
      aside={<BriefGuide />}
      createLabel={TEXT.create}
      namePlaceholder={TEXT.namePlaceholder}
      fieldLabels={{
        ...choiceLabels(manifest),
        ...NEW_MACHINE_FIELD_LABELS,
      }}
      blocked={image === null}
      pendingText={image?.imported ? TEXT.creating : TEXT.importing}
      submit={async (definition) => {
        if (!image) throw new Error(TEXT.needCheck);
        try {
          return await machineNewApi.create({
            definition,
            image: {
              url: image.address,
              sha256: image.sha256,
              manifest_sha256: image.manifest_sha256,
            },
          });
        } catch (error) {
          // Show the current hash and release, if the address names one.
          if (error instanceof ApiError && error.code === "image_changed")
            void check.refetch();
          throw error;
        }
      }}
    >
      <div className="new-agent-field">
        <label className="new-agent-label" htmlFor={briefId}>
          {NEW_AGENT_TEXT.brief}
        </label>
        <textarea
          id={briefId}
          className="new-machine-brief"
          data-path="operator_instructions"
          rows={4}
          placeholder={TEXT.briefPlaceholder}
          value={brief}
          onChange={(e) => {
            setBrief(e.target.value);
          }}
        />
      </div>

      <div className="new-agent-field">
        <label className="new-agent-label" htmlFor={`${briefId}-image`}>
          {TEXT.image}
        </label>
        <p className="new-agent-hint" id={`${briefId}-image-hint`}>
          {TEXT.imageHint}
        </p>
        <input
          id={`${briefId}-image`}
          type="text"
          data-path="image.url"
          inputMode="url"
          autoComplete="off"
          autoCapitalize="off"
          spellCheck={false}
          aria-describedby={`${briefId}-image-hint`}
          value={typed ?? defaultImage}
          onChange={(e) => {
            setTyped(e.target.value);
          }}
          onBlur={() => {
            if (url && url !== address) setAsked(url);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              runCheck();
            }
          }}
        />
        <ImageLine
          image={image}
          pending={check.isFetching}
          error={url === address ? check.error : null}
        />
        <div className="machine-image-actions">
          {image || check.isFetching ? null : (
            <button type="button" disabled={!url} onClick={runCheck}>
              {TEXT.check}
            </button>
          )}
          {url === defaultImage ? null : (
            <button
              type="button"
              onClick={() => {
                setTyped(null);
                setAsked(null);
              }}
            >
              {TEXT.useDefault}
            </button>
          )}
        </div>
      </div>

      <div className="new-machine-group">
        <label className="new-machine-check">
          <input
            type="checkbox"
            checked={standard}
            onChange={(e) => {
              setStandard(e.target.checked);
            }}
          />
          {STANDARD_HOSTS_TEXT.allow}
        </label>
        <p className="new-machine-note">{STANDARD_HOSTS_TEXT.note}</p>
        <StandardHosts />
      </div>

      {manifest ? (
        <TemplateGroups
          key={imageId}
          manifest={manifest}
          draft={templateDraft}
          onChange={(draft) => {
            setTemplate({ image: imageId, draft });
          }}
        />
      ) : null}

      <div className="new-machine-group">
        <label className="new-machine-check">
          <input
            type="checkbox"
            checked={customSkills}
            onChange={(e) => {
              setCustomSkills(e.target.checked);
              if (!e.target.checked) setChosen(null);
            }}
          />
          {TEXT.skills}
        </label>
        {customSkills ? (
          <SkillPicker
            names={names}
            onChange={(next) => {
              setChosen(next);
            }}
          />
        ) : defaults.length ? (
          <ul className="new-machine-chips" aria-label={TEXT.defaultSkills}>
            {defaults.map((name) => (
              <li key={name}>
                <code>{name}</code>
              </li>
            ))}
          </ul>
        ) : (
          <p className="new-machine-note">{TEXT.noDefaultSkills}</p>
        )}
      </div>

      <div className="new-machine-group">
        <label className="new-machine-check">
          <input
            type="checkbox"
            checked={customLimits}
            onChange={(e) => {
              setCustomLimits(e.target.checked);
              if (!e.target.checked) setLimits(null);
            }}
          />
          {TEXT.limits}
        </label>
        {customLimits ? (
          <LimitInputs
            data={data}
            draft={draft}
            onChange={(next) => {
              setLimits(next);
            }}
          />
        ) : (
          <p className="new-machine-note">{TEXT.defaultLimits(data.limits)}</p>
        )}
      </div>
    </NewAgentForm>
  );
}

function draftOf(data: MachineNew): LimitDraft {
  return {
    daily_usd: data.limits.daily_usd.toFixed(2),
    memory_mib: String(data.limits.memory_mib),
    cpus: String(data.limits.cpus),
    disk_gib: String(data.limits.disk_gib),
  };
}

/** The release and the hash of the image, or why there is none. */
function ImageLine({
  image,
  pending,
  error,
}: {
  image: ImageCheck | null;
  pending: boolean;
  error: unknown;
}) {
  if (pending)
    return (
      <p className="machine-check" role="status">
        {TEXT.checking}
      </p>
    );
  if (error) return <ErrorMessage error={error} />;
  if (!image)
    return (
      <p className="machine-check" role="status">
        {TEXT.needCheck}
      </p>
    );
  return (
    <div className="machine-check machine-check-found" role="status">
      <svg width="10" height="8" viewBox="0 0 10 8" aria-hidden="true">
        <path d="M1 4l3 3 5-6" fill="none" strokeWidth="1.6" />
      </svg>
      <span>
        {image.release === null
          ? TEXT.noRelease
          : TEXT.release(nameText(image.release, 80))}
        {" · SHA-256 "}
        <code>{image.sha256}</code>
        {` · ${image.imported ? TEXT.imported : TEXT.notImported}`}
      </span>
    </div>
  );
}

/** The choices for the template, and the groups that are open. */
interface TemplateDraft {
  skills: boolean;
  settings: boolean;
  choices: MachineTemplate;
}

const NO_TEMPLATE_DRAFT: TemplateDraft = {
  skills: false,
  settings: false,
  choices: NO_CHOICES,
};

/** The skills and the settings of the template (TASK-297.1). Each group is folded:
 * a person can make an agent with the defaults of the image. To fold a group again
 * brings its defaults back. */
function TemplateGroups({
  manifest,
  draft,
  onChange,
}: {
  manifest: ImageManifest;
  draft: TemplateDraft;
  onChange: (draft: TemplateDraft) => void;
}) {
  const { skills, settings, choices } = draft;
  const choose = (next: MachineTemplate) => {
    onChange({ ...draft, choices: next });
  };
  const on = manifest.skills.filter((s) => s.default);
  return (
    <>
      {manifest.skills.length ? (
        <div className="new-machine-group">
          <label className="new-machine-check">
            <input
              type="checkbox"
              checked={skills}
              onChange={(e) => {
                onChange({
                  ...draft,
                  skills: e.target.checked,
                  choices: { ...choices, skills: {} },
                });
              }}
            />
            {TEXT.templateSkills}
          </label>
          {skills ? (
            <div className="new-machine-skills">
              <div className="setting-table new-machine-template">
                <TemplateSkills
                  skills={manifest.skills}
                  choices={choices}
                  onTurn={(name, value) => {
                    choose(withSkill(choices, name, value));
                  }}
                />
              </div>
            </div>
          ) : on.length ? (
            <ul
              className="new-machine-chips"
              aria-label={TEXT.templateSkillsOn}
            >
              {on.map((skill) => (
                <li key={skill.name}>
                  <code>{skillTitle(skill)}</code>
                </li>
              ))}
            </ul>
          ) : (
            <p className="new-machine-note">{TEXT.noTemplateSkills}</p>
          )}
        </div>
      ) : null}
      {manifest.settings.length ? (
        <div className="new-machine-group">
          <label className="new-machine-check">
            <input
              type="checkbox"
              checked={settings}
              onChange={(e) => {
                onChange({
                  ...draft,
                  settings: e.target.checked,
                  choices: { ...choices, settings: {} },
                });
              }}
            />
            {TEXT.templateSettings}
          </label>
          {settings ? (
            <ul
              className="template-settings new-machine-template"
              aria-label={TEMPLATE_TEXT.settings}
            >
              {manifest.settings.map((setting) => (
                <DraftSetting
                  key={setting.key}
                  setting={setting}
                  choices={choices}
                  onChange={choose}
                />
              ))}
            </ul>
          ) : (
            <p className="new-machine-note">
              {TEXT.templateSettingsNote(
                manifest.settings.map((s) => nameText(s.label, 100)).join(", "),
              )}
            </p>
          )}
        </div>
      ) : null}
    </>
  );
}

function DraftSetting({
  setting,
  choices,
  onChange,
}: {
  setting: TemplateSetting;
  choices: MachineTemplate;
  onChange: (choices: MachineTemplate) => void;
}) {
  // The typed text: "1." is no other number than "1", but it is another text.
  const [text, setText] = useState(() =>
    String(choiceOf(setting, choices) ?? ""),
  );
  const value = valueOf(setting, choices);
  const problem = numberProblem(setting, text);
  return (
    <SettingRow setting={setting} note={problem ?? settingNote(setting, value)}>
      {(ids) =>
        isPick(setting) ? (
          <PickControl
            {...ids}
            setting={setting}
            value={value}
            onPick={(next) => {
              onChange(withValue(choices, setting.key, next));
            }}
          />
        ) : (
          <input
            {...ids}
            {...inputOf(setting)}
            data-path={`machine.template.settings.${setting.key}`}
            autoComplete="off"
            placeholder={
              setting.default === null ? "" : String(setting.default)
            }
            aria-invalid={problem !== null}
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              onChange(
                withValue(
                  choices,
                  setting.key,
                  typedValue(setting, e.target.value),
                ),
              );
            }}
          />
        )
      }
    </SettingRow>
  );
}

/** The finder and the installed skills, each with a switch for this
 * agent. */
function SkillPicker({
  names,
  onChange,
}: {
  names: readonly string[];
  onChange: (names: readonly string[]) => void;
}) {
  const library = useQuery(skillsQuery("shared"));
  return (
    <div className="new-machine-skills">
      <SkillFinder
        onInstalled={(skill) => {
          if (!names.includes(skill.name)) onChange([...names, skill.name]);
        }}
      />
      <ErrorMessage error={library.error} />
      {library.isPending ? <Loading /> : null}
      {library.data ? (
        <div className="setting-table">
          <div className="skill-head" aria-hidden="true">
            <span>{TEXT.installed}</span>
            <span>{TEXT.onForAgent}</span>
          </div>
          <ul className="skill-list" aria-label={TEXT.installed}>
            {library.data.map((skill) => {
              const checked = names.includes(skill.name);
              const label = sourceLabel(skill.source);
              return (
                <li key={skill.name}>
                  <div className="skill-text">
                    <span className="skill-name">
                      <code>{skill.name}</code>
                      <span
                        className={
                          label === "GitHub"
                            ? "skill-source skill-source-github"
                            : "skill-source"
                        }
                      >
                        {label}
                      </span>
                    </span>
                    <span className="skill-help">
                      {nameText(skill.description, 200)}
                    </span>
                  </div>
                  <label className="switch">
                    <input
                      type="checkbox"
                      role="switch"
                      aria-label={`${skill.name} ${TEXT.onForAgent.toLowerCase()}`}
                      checked={checked}
                      onChange={() => {
                        onChange(
                          checked
                            ? names.filter((name) => name !== skill.name)
                            : [...names, skill.name],
                        );
                      }}
                    />
                  </label>
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

function LimitInputs({
  data,
  draft,
  onChange,
}: {
  data: MachineNew;
  draft: LimitDraft;
  onChange: (draft: LimitDraft) => void;
}) {
  const id = useId();
  const max = data.limits.max;
  const rows: {
    field: keyof LimitDraft;
    label: string;
    step: string;
    min: number;
    max: number;
    shown: string;
  }[] = [
    {
      field: "daily_usd",
      label: TEXT.budget,
      step: "0.01",
      min: 0,
      max: max.daily_usd,
      shown: `${max.daily_usd.toFixed(2)} USD`,
    },
    {
      field: "memory_mib",
      label: TEXT.memory,
      step: "64",
      min: 128,
      max: max.memory_mib,
      shown: `${String(max.memory_mib)} MiB`,
    },
    {
      field: "cpus",
      label: TEXT.cpus,
      step: "0.1",
      min: 0.1,
      max: max.cpus,
      shown: String(max.cpus),
    },
    {
      field: "disk_gib",
      label: TEXT.disk,
      step: "1",
      min: 1,
      max: max.disk_gib,
      shown: `${String(max.disk_gib)} GiB`,
    },
  ];
  return (
    <div className="new-machine-limits">
      {rows.map((row) => (
        <div className="new-agent-field" key={row.field}>
          <label className="new-agent-label" htmlFor={`${id}-${row.field}`}>
            {row.label}
          </label>
          <input
            id={`${id}-${row.field}`}
            type="number"
            data-path={
              row.field === "daily_usd"
                ? "budget.daily_usd"
                : `machine.limits.${row.field}`
            }
            aria-describedby={`${id}-${row.field}-hint`}
            inputMode="decimal"
            step={row.step}
            min={row.min}
            max={row.max}
            value={draft[row.field]}
            onChange={(e) => {
              onChange({ ...draft, [row.field]: e.target.value });
            }}
          />
          <span className="new-agent-hint" id={`${id}-${row.field}-hint`}>
            {TEXT.max(row.shown)}
          </span>
        </div>
      ))}
    </div>
  );
}
