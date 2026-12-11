import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, api } from "../../api/client";
import { keys, librarySkillsQuery } from "../../api/queries";
import type { Agent } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { visible } from "../../components/plainText";
import { Loading } from "../../components/ui";
import { issuePath } from "../../definition";
import { DEFINITION_FIELDS, NOTES } from "../../help";

/**
 * The library skills of a code agent (TASK-115): one checkbox for each
 * skill of the library and each installed skill (TASK-230). The skills
 * stay read-only; only the selection changes. A save sends the current
 * definition with only `library_skills` changed. A version conflict keeps
 * the draft and loads the current definition.
 */
export function LibrarySkills({
  agent,
  onReload,
}: {
  agent: Agent;
  onReload: () => Promise<void>;
}) {
  const client = useQueryClient();
  const library = useQuery(librarySkillsQuery());
  const current = agent.definition.library_skills ?? [];
  // null: no edit, so the selection follows the saved value.
  const [draft, setDraft] = useState<string[] | null>(null);
  const chosen = draft ?? current;
  const dirty =
    draft !== null &&
    (draft.length !== current.length ||
      draft.some((name) => !current.includes(name)));
  const save = useMutation({
    mutationFn: (names: string[]) =>
      api.updateAgent(
        agent.id,
        { ...agent.definition, library_skills: names },
        agent.version,
      ),
    onSuccess: async (result) => {
      client.setQueryData(keys.agent(agent.id), result);
      setDraft(null);
      await client.invalidateQueries({ queryKey: keys.agents });
    },
    onError: async (err) => {
      if (err instanceof ApiError && err.code === "version_conflict")
        await onReload();
    },
  });
  const label = DEFINITION_FIELDS.library_skills?.label ?? "Library skills";
  if (library.error) return <ErrorMessage error={library.error} />;
  if (!library.data) return <Loading />;
  const known = new Set(library.data.map((s) => s.name));
  // A selected name that the library no longer has: shown, so that the
  // operator can remove it.
  const missing = chosen.filter((name) => !known.has(name));
  const error = save.error instanceof ApiError ? save.error : null;
  const conflict = error?.code === "version_conflict";
  const issues = error?.issues ?? [];
  const toggle = (name: string) => {
    setDraft(
      chosen.includes(name)
        ? chosen.filter((n) => n !== name)
        : [...chosen, name],
    );
  };
  return (
    <form
      className="library-skills"
      data-path="library_skills"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate(chosen);
      }}
    >
      <fieldset>
        <legend title={DEFINITION_FIELDS.library_skills?.help}>
          {label}{" "}
          <span className="muted">
            {chosen.length} of {library.data.length}
          </span>
        </legend>
        <ul>
          {library.data.map((skill) => (
            <li key={skill.name}>
              <label>
                <input
                  type="checkbox"
                  checked={chosen.includes(skill.name)}
                  onChange={() => {
                    toggle(skill.name);
                  }}
                />
                <span>
                  <code>{skill.name}</code>
                  <span className="muted">{visible(skill.description)}</span>
                </span>
              </label>
            </li>
          ))}
          {missing.map((name) => (
            <li key={name}>
              <label>
                <input
                  type="checkbox"
                  checked
                  onChange={() => {
                    toggle(name);
                  }}
                />
                <span>
                  <code>{name}</code>
                  <span className="muted">Not installed.</span>
                </span>
              </label>
            </li>
          ))}
        </ul>
      </fieldset>
      {dirty ? (
        <div className="toolbar">
          <button
            type="submit"
            className="primary"
            disabled={save.isPending}
            aria-busy={save.isPending}
          >
            Save
          </button>
          <button
            type="button"
            onClick={() => {
              save.reset();
              setDraft(null);
            }}
          >
            Discard
          </button>
        </div>
      ) : null}
      {conflict ? (
        <p className="error-box" role="alert">
          {NOTES.librarySkillsConflict}
        </p>
      ) : issues.length ? (
        <div className="error-box" role="alert">
          {issues.map((issue, i) => (
            <p key={i}>
              <code>{issuePath(issue) || "(definition)"}</code>: {issue.msg}
            </p>
          ))}
        </div>
      ) : (
        <ErrorMessage error={save.error} />
      )}
    </form>
  );
}
