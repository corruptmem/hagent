import { useMutation, useQuery } from "@tanstack/react-query";
import { useId, useRef, useState } from "react";
import {
  machineNewApi,
  machineNewKeys,
  type MachineNew,
  type TemplatePreview,
} from "../../api/machineNew";
import { skillsQuery } from "../../api/queries";
import type { AgentDefinition } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { nameText } from "../../components/plainText";
import { SkillFinder } from "../../components/skills/SkillFinder";
import { sourceLabel } from "../../components/skills/skillSource";
import { Loading } from "../../components/ui";
import { NEW_AGENT_TEXT, NEW_MACHINE_TEXT as TEXT } from "../../help";
import { BriefGuide } from "../BriefGuide";
import { NewAgentForm } from "../NewAgentForm";
import type { NewAgentProps } from "../registry";
import "./newMachine.css";

type Base = "default" | "template";

/** The text values of the limit inputs. */
interface LimitDraft {
  daily_usd: string;
  memory_mib: string;
  cpus: string;
  disk_gib: string;
}

/** The short form of a commit, as git shows it. */
const short = (commit: string) => commit.slice(0, 7);

/** The facts of the check line: the base, the setup script, the entry and
 * the ports. */
function previewFacts(preview: TemplatePreview): string[] {
  const facts = [preview.base.label, preview.setup ? TEXT.setup : TEXT.noSetup];
  if (preview.agent) facts.push(preview.agent);
  const ports = preview.ports;
  const first = ports[0];
  if (ports.length === 1 && first) facts.push(TEXT.port(1, first.name));
  else if (ports.length > 1) facts.push(TEXT.port(ports.length, "network"));
  return facts;
}

/** A number of an input, or null for an empty or bad value. */
function numberOf(text: string): number | null {
  if (!text.trim()) return null;
  const value = Number(text);
  return Number.isFinite(value) ? value : null;
}

/**
 * The creation screen of a machine agent (TASK-210.3, TASK-210.30): the
 * name, the brief, the machine base (the default template or another
 * repository), the skills and the limits. A template must pass the check
 * before Create; the create names the commit that the check showed, and
 * the app builds from that commit.
 */
export default function NewMachineAgent({ kind }: NewAgentProps) {
  const info = useQuery({
    queryKey: machineNewKeys.defaults,
    queryFn: machineNewApi.defaults,
  });
  const [brief, setBrief] = useState("");
  const [base, setBase] = useState<Base>("default");
  const [url, setUrl] = useState("");
  const [key, setKey] = useState("");
  const [preview, setPreview] = useState<TemplatePreview | null>(null);
  const [customSkills, setCustomSkills] = useState(false);
  const [chosen, setChosen] = useState<readonly string[] | null>(null);
  const [customLimits, setCustomLimits] = useState(false);
  const [limits, setLimits] = useState<LimitDraft | null>(null);
  const [pypi, setPypi] = useState(true);
  const briefId = useId();

  const check = useMutation({
    mutationFn: (args: { url: string; ref: string | null }) =>
      machineNewApi.check({
        url: args.url,
        ref: args.ref,
        deploy_key: key.trim() || null,
      }),
    onSuccess: setPreview,
    onMutate: () => {
      setPreview(null);
    },
  });

  // The default template (TASK-261.2): the page shows its commit, and the
  // create names that commit.
  const defaultUrl = info.data?.template ?? null;
  const standard = useQuery({
    queryKey: machineNewKeys.template(defaultUrl ?? ""),
    queryFn: () => machineNewApi.check({ url: defaultUrl ?? "" }),
    enabled: defaultUrl !== null && base === "default",
    retry: false,
    refetchOnWindowFocus: false,
  });

  if (info.error) return <ErrorMessage error={info.error} />;
  if (!info.data) return <Loading />;
  const data = info.data;
  const defaults = data.skills.map((s) => s.name);
  const names = chosen ?? defaults;
  const draft = limits ?? draftOf(data);
  const current =
    preview !== null && preview.url === url.trim() ? preview : null;
  const picked = base === "template" ? current : (standard.data ?? null);
  const blocked =
    base === "template"
      ? current === null || check.isPending
      : defaultUrl !== null && picked === null;

  const runCheck = (ref: string | null) => {
    const typed = url.trim();
    if (!typed) return;
    check.mutate({ url: typed, ref });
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
        ...(pypi ? {} : { egress: [] }),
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
      blocked={blocked}
      submit={(definition) =>
        machineNewApi.create({
          definition,
          template: picked
            ? {
                url: picked.url,
                ref: picked.ref,
                ref_kind: picked.ref_kind,
                commit: picked.commit,
              }
            : null,
          deploy_key: base === "template" && key.trim() ? key : null,
        })
      }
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
        <span className="new-agent-label" id={`${briefId}-base`}>
          {TEXT.base}
        </span>
        <div
          className="machine-base"
          role="radiogroup"
          aria-labelledby={`${briefId}-base`}
        >
          <BaseCard
            checked={base === "default"}
            title={defaultUrl === null ? TEXT.plainTitle : TEXT.defaultTitle}
            text={defaultUrl === null ? TEXT.plainText : TEXT.defaultText}
            onPick={() => {
              setBase("default");
            }}
          />
          <BaseCard
            checked={base === "template"}
            title={TEXT.templateTitle}
            text={TEXT.templateText}
            onPick={() => {
              setBase("template");
            }}
          />
        </div>
        {base === "template" ? (
          <Template
            url={url}
            onUrl={setUrl}
            deployKey={key}
            onDeployKey={setKey}
            preview={current}
            pending={check.isPending}
            error={check.error}
            onCheck={runCheck}
          />
        ) : defaultUrl !== null ? (
          <div className="machine-template">
            <code className="machine-default-url">{defaultUrl}</code>
            <CheckLine
              preview={standard.data ?? null}
              pending={standard.isFetching}
              error={standard.error}
            />
            {standard.error && !standard.isFetching ? (
              <button
                type="button"
                className="machine-again"
                onClick={() => {
                  void standard.refetch();
                }}
              >
                {TEXT.tryAgain}
              </button>
            ) : null}
          </div>
        ) : null}
      </div>

      <div className="new-machine-group">
        <label className="new-machine-check">
          <input
            type="checkbox"
            checked={pypi}
            onChange={(e) => {
              setPypi(e.target.checked);
            }}
          />
          {TEXT.pypi}
        </label>
        <p className="new-machine-note">{TEXT.pypiNote}</p>
      </div>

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

function BaseCard({
  checked,
  title,
  text,
  onPick,
}: {
  checked: boolean;
  title: string;
  text: string;
  onPick: () => void;
}) {
  return (
    <button
      type="button"
      role="radio"
      aria-checked={checked}
      className="machine-base-card"
      onClick={onPick}
    >
      <span className="machine-base-dot" aria-hidden="true" />
      <span>
        <span className="machine-base-title">{title}</span>
        <span className="machine-base-text">{text}</span>
      </span>
    </button>
  );
}

/** The repository field with its branch picker, the check line and the
 * deploy key of a private repository. */
function Template({
  url,
  onUrl,
  deployKey,
  onDeployKey,
  preview,
  pending,
  error,
  onCheck,
}: {
  url: string;
  onUrl: (url: string) => void;
  deployKey: string;
  onDeployKey: (key: string) => void;
  preview: TemplatePreview | null;
  pending: boolean;
  error: unknown;
  onCheck: (ref: string | null) => void;
}) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const ref = preview?.ref ?? "main";
  return (
    <div className="machine-template">
      <div className="new-agent-field">
        <label className="new-agent-label" htmlFor={`${id}-url`}>
          {TEXT.repository}
        </label>
        <div className="machine-repo">
          <div className="machine-repo-field">
            <input
              id={`${id}-url`}
              type="text"
              data-path="template.url"
              inputMode="url"
              autoComplete="off"
              spellCheck={false}
              placeholder={TEXT.repositoryPlaceholder}
              value={url}
              onChange={(e) => {
                onUrl(e.target.value);
              }}
              onBlur={() => {
                if (url.trim() && preview?.url !== url.trim()) onCheck(null);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  onCheck(null);
                }
              }}
            />
            <button
              ref={button}
              type="button"
              className="machine-ref"
              aria-haspopup="listbox"
              aria-expanded={open}
              aria-label={`${TEXT.ref}: ${ref}`}
              disabled={!preview || pending}
              onClick={() => {
                setOpen(!open);
              }}
            >
              <BranchIcon />
              <code>{ref}</code>
              <span aria-hidden="true">⌄</span>
            </button>
          </div>
          {open && preview ? (
            <ul
              className="machine-ref-menu"
              role="listbox"
              aria-label={TEXT.ref}
            >
              {preview.refs.map((item) => (
                <li key={`${item.kind}:${item.name}`}>
                  <button
                    type="button"
                    role="option"
                    aria-selected={item.name === preview.ref}
                    onClick={() => {
                      setOpen(false);
                      button.current?.focus();
                      if (item.name !== preview.ref) onCheck(item.name);
                    }}
                  >
                    <code>{item.name}</code>
                    <span>{item.kind}</span>
                  </button>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
        <CheckLine preview={preview} pending={pending} error={error} />
      </div>
      <details className="machine-key">
        <summary>{TEXT.privateRepo}</summary>
        <div className="new-agent-field">
          <label className="new-agent-label" htmlFor={`${id}-key`}>
            {TEXT.deployKey}
          </label>
          <p className="new-agent-hint" id={`${id}-key-hint`}>
            {TEXT.deployKeyHint}
          </p>
          <textarea
            id={`${id}-key`}
            className="machine-key-text"
            aria-describedby={`${id}-key-hint`}
            autoComplete="off"
            spellCheck={false}
            rows={4}
            value={deployKey}
            onChange={(e) => {
              onDeployKey(e.target.value);
            }}
          />
        </div>
      </details>
    </div>
  );
}

function CheckLine({
  preview,
  pending,
  error,
}: {
  preview: TemplatePreview | null;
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
  if (!preview)
    return (
      <p className="machine-check" role="status">
        {TEXT.needCheck}
      </p>
    );
  const key = preview.host_key;
  return (
    <>
      <p className="machine-check machine-check-found" role="status">
        <svg width="10" height="8" viewBox="0 0 10 8" aria-hidden="true">
          <path d="M1 4l3 3 5-6" fill="none" strokeWidth="1.6" />
        </svg>
        <span>
          {TEXT.found} <code>{short(preview.commit)}</code>
          {previewFacts(preview).map((fact) => ` · ${fact}`)}
        </span>
      </p>
      {key?.first_use ? (
        <p className="machine-host-key">
          {TEXT.hostKey(key.host, key.type)} <code>{key.fingerprint}</code>
        </p>
      ) : null}
    </>
  );
}

function BranchIcon() {
  return (
    <svg width="13" height="13" viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="6" cy="5" r="2.2" />
      <circle cx="6" cy="19" r="2.2" />
      <circle cx="18" cy="8" r="2.2" />
      <path d="M6 7v10M18 10c0 4-6 3-11.2 7" />
    </svg>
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
