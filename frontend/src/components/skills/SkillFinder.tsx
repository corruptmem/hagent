import {
  keepPreviousData,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import { api } from "../../api/client";
import { keys, skillFindQuery } from "../../api/queries";
import type { FoundSkill, Skill, SkillImport } from "../../api/types";
import { SKILL_FINDER as TEXT } from "../../help";
import { ErrorMessage } from "../ErrorMessage";
import { formatTime } from "../format";
import { nameText } from "../plainText";
import { Dialog, Icon, Loading } from "../ui";
import { useOneAtATime } from "../useOneAtATime";
import { ActionError } from "./ActionError";
import { SkillReview } from "./SkillReview";
import { placeText } from "./skillSource";

/** The app searches when the person stops to type: GitHub answers only a
 * few searches each minute. */
const PAUSE_MS = 600;
const MIN_LENGTH = 3;

/** The agent that gets the skills. */
export interface FinderAgent {
  /** The skills that it has. */
  names: ReadonlySet<string>;
  /** Add a skill of the shared library. */
  onAdd: (name: string) => void;
}

function importOf(skill: FoundSkill): SkillImport {
  return {
    kind: "github",
    url: skill.url ?? "",
    ...(skill.ref ? { ref: skill.ref } : {}),
    ...(skill.path ? { path: skill.path } : {}),
  };
}

/**
 * The finder of skills (TASK-230): a search box for the skill library and
 * GitHub, the list of the found skills, and the dialog that shows a skill
 * before Install. Each screen that installs skills uses it. It installs
 * into the shared library; `onInstalled` does the next step of the screen.
 * With `agent`, the finder adds skills to one agent (TASK-210.29): a skill
 * that the library has gets the button Add.
 */
export function SkillFinder({
  onInstalled,
  agent,
}: {
  onInstalled?: (skill: Skill) => void;
  agent?: FinderAgent;
}) {
  const box = useRef<HTMLInputElement>(null);
  const [typed, setTyped] = useState("");
  const [query, setQuery] = useState("");
  const [chosen, setChosen] = useState<FoundSkill | null>(null);
  const [done, setDone] = useState("");
  const wanted = typed.trim();
  const active = wanted.length >= MIN_LENGTH;
  useEffect(() => {
    if (!active) return undefined;
    const timer = setTimeout(() => {
      setQuery(wanted);
    }, PAUSE_MS);
    return () => {
      clearTimeout(timer);
    };
  }, [active, wanted]);
  const found = useQuery({
    ...skillFindQuery(query),
    enabled: active && query !== "",
    placeholderData: keepPreviousData,
  });
  const helpId = useId();
  const busy = active && (query !== wanted || found.isFetching);
  /** Search now: the person does not wait for the pause. */
  const search = () => {
    if (!active) return;
    // After a limit or a fault, the same words search again.
    const again = query === wanted && (found.isError || found.data?.notice);
    if (again && !found.isFetching) void found.refetch();
    setQuery(wanted);
  };
  const input = (
    <label className="skill-finder-box">
      <Icon name="search" />
      <input
        ref={box}
        type="search"
        aria-label={TEXT.label}
        aria-describedby={helpId}
        placeholder={TEXT.placeholder}
        autoComplete="off"
        spellCheck={false}
        maxLength={500}
        value={typed}
        onChange={(e) => {
          setTyped(e.target.value);
          setDone("");
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            search();
          }
        }}
      />
    </label>
  );
  return (
    <div className="skill-finder">
      {agent ? (
        <div className="skill-finder-bar">
          {input}
          <button
            type="button"
            className="primary"
            onClick={() => {
              if (!active) box.current?.focus();
              search();
            }}
          >
            {TEXT.addSkill}
          </button>
        </div>
      ) : (
        input
      )}
      <span id={helpId} className="visually-hidden">
        {TEXT.footer}
      </span>
      <p className="skill-note" role="status" hidden={!done && !busy}>
        {busy ? TEXT.searching : done}
      </p>
      {active && found.error ? <ErrorMessage error={found.error} /> : null}
      {active && found.data ? (
        <div className="skill-found" aria-busy={busy}>
          {found.data.results.length ? (
            <ul className="skill-list" aria-label="Skills found">
              {found.data.results.map((skill) => (
                <FoundRow
                  key={`${skill.source} ${skill.url ?? ""} ${skill.path ?? ""} ${skill.name}`}
                  skill={skill}
                  agent={agent}
                  onInstall={() => {
                    setChosen(skill);
                  }}
                />
              ))}
            </ul>
          ) : found.data.notice || busy ? null : (
            <p className="skill-note">{TEXT.none}</p>
          )}
          {found.data.notice ? (
            <p className="skill-note" role="status">
              {found.data.notice.message}.
              {found.data.notice.retry_at
                ? ` ${TEXT.retry} ${formatTime(found.data.notice.retry_at)}.`
                : null}
            </p>
          ) : null}
          <p className="skill-note" aria-hidden="true">
            {TEXT.footer}
          </p>
        </div>
      ) : null}
      {chosen ? (
        <InstallDialog
          skill={chosen}
          action={agent ? TEXT.installAndAdd : TEXT.install}
          onClose={() => {
            setChosen(null);
          }}
          onInstalled={(skill) => {
            setChosen(null);
            setDone(
              `${nameText(skill.name, 64)} ${agent ? TEXT.installedInLibrary : TEXT.installedDone}`,
            );
            onInstalled?.(skill);
          }}
        />
      ) : null}
    </div>
  );
}

function FoundRow({
  skill,
  agent,
  onInstall,
}: {
  skill: FoundSkill;
  agent: FinderAgent | undefined;
  onInstall: () => void;
}) {
  const name = nameText(skill.name, 64);
  const place =
    skill.source === "library"
      ? "hagent library"
      : nameText(placeText(skill.url, skill.path) || "installed");
  const stateId = useId();
  const row = `found ${skill.source} ${skill.url ?? ""} ${skill.path ?? ""} ${skill.name}`;
  return (
    <li {...(agent ? { "data-row": row, tabIndex: -1 } : {})}>
      <div className="skill-text">
        <span className="skill-name">
          <code>{name}</code>
          <span className="skill-place">{place}</span>
        </span>
        <span className="skill-help">{nameText(skill.description, 400)}</span>
      </div>
      {skill.state === "available" ? (
        <button
          type="button"
          className="primary"
          aria-haspopup="dialog"
          aria-label={`${TEXT.install} ${name}`}
          onClick={onInstall}
        >
          {TEXT.install}
        </button>
      ) : agent && skill.state === "installed" ? (
        skill.skill_id === null ? (
          <span className="skill-state">{TEXT.codeAgentsOnly}</span>
        ) : agent.names.has(skill.name) ? (
          <span className="skill-state skill-state-installed">
            {TEXT.added}
          </span>
        ) : (
          <button
            type="button"
            className="primary"
            aria-label={`${TEXT.add} ${name}`}
            onClick={() => {
              agent.onAdd(skill.name);
            }}
          >
            {TEXT.add}
          </button>
        )
      ) : skill.state === "installed" ? (
        <span className="skill-state skill-state-installed">
          {TEXT.installed}
        </span>
      ) : (
        <span
          className="skill-state"
          title={TEXT.nameTakenHelp}
          aria-describedby={stateId}
        >
          {TEXT.nameTaken}
          <span id={stateId} className="visually-hidden">
            {TEXT.nameTakenHelp}
          </span>
        </span>
      )}
    </li>
  );
}

/** Shows the skill at its commit, then installs exactly this content. */
function InstallDialog({
  skill,
  action,
  onClose,
  onInstalled,
}: {
  skill: FoundSkill;
  /** The text of the button. */
  action: string;
  onClose: () => void;
  onInstalled: (skill: Skill) => void;
}) {
  const client = useQueryClient();
  const preview = useQuery({
    queryKey: ["skill-preview", skill.url, skill.ref, skill.path],
    queryFn: () => api.previewSkill(importOf(skill)),
    retry: false,
    // The content on the screen is the content of the install: no reload.
    staleTime: Infinity,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const install = useMutation({
    mutationFn: api.importSkill,
    onSuccess: async (result) => {
      await Promise.all([
        client.invalidateQueries({ queryKey: keys.skills }),
        client.invalidateQueries({ queryKey: keys.librarySkills }),
      ]);
      onInstalled(result.skill);
    },
  });
  const save = useOneAtATime(install.mutateAsync);
  const data = preview.data;
  return (
    <Dialog
      label={`${TEXT.install} ${nameText(skill.name, 64)}`}
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="primary"
            // Not disabled while it runs: a disabled button loses the focus,
            // and Escape then does not reach the dialog.
            disabled={!data}
            aria-busy={install.isPending}
            onClick={() => {
              if (data)
                save({
                  ...importOf(skill),
                  commit: data.source.pin ?? "",
                  sha256: data.sha256,
                });
            }}
          >
            {action}
          </button>
        </>
      }
    >
      {preview.isPending ? <Loading /> : null}
      <ErrorMessage error={preview.error} />
      {data ? <SkillReview preview={data} /> : null}
      <ActionError error={install.error} title={TEXT.notInstalled} />
    </Dialog>
  );
}
