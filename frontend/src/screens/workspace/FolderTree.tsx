import { useInfiniteQuery } from "@tanstack/react-query";
import { workspaceFolderQuery } from "../../api/queries";
import { NOTES } from "../../help";
import { partLabel } from "./paths";

/**
 * The folder tree of the workspace explorer (task-45). Each open node
 * loads its own folder with the folder route, so the tree never loads the
 * whole workspace. It shares the cache of the table when the table sorts
 * by name.
 */
export function FolderTree({
  agentId,
  current,
  expanded,
  onToggle,
  onOpen,
}: {
  agentId: string;
  current: string;
  expanded: ReadonlySet<string>;
  onToggle: (path: string) => void;
  onOpen: (path: string) => void;
}) {
  return (
    <nav className="ws-tree" aria-label="Folders">
      <ul>
        <li>
          <div className="ws-tree-row">
            <span className="ws-tree-toggle" aria-hidden="true" />
            <button
              type="button"
              className="link"
              aria-current={current === "" ? "page" : undefined}
              onClick={() => {
                onOpen("");
              }}
            >
              Workspace
            </button>
          </div>
          <Children
            agentId={agentId}
            path=""
            current={current}
            expanded={expanded}
            onToggle={onToggle}
            onOpen={onOpen}
          />
        </li>
      </ul>
    </nav>
  );
}

function Children({
  agentId,
  path,
  current,
  expanded,
  onToggle,
  onOpen,
}: {
  agentId: string;
  path: string;
  current: string;
  expanded: ReadonlySet<string>;
  onToggle: (path: string) => void;
  onOpen: (path: string) => void;
}) {
  const folder = useInfiniteQuery(
    workspaceFolderQuery(agentId, path, "name", "asc"),
  );
  const first = folder.data?.pages[0];
  if (!first) return null;
  // The tree can open only a folder that the routes can name.
  const dirs = first.entries.filter((e) => e.kind === "dir" && e.addressable);
  // Folders come first, so a full page that ends with a folder may have
  // more folders after it.
  const more =
    first.truncated && first.entries[first.entries.length - 1]?.kind === "dir";
  if (dirs.length === 0) return null;
  return (
    <ul>
      {dirs.map((dir, index) => {
        const open = expanded.has(dir.path);
        const hasChildren = (dir.entries ?? 0) > 0;
        return (
          <li key={`${index}:${dir.path}`}>
            <div className="ws-tree-row">
              {hasChildren ? (
                <button
                  type="button"
                  className="link ws-tree-toggle"
                  aria-expanded={open}
                  aria-label={`${open ? "Collapse" : "Expand"} ${dir.path}`}
                  onClick={() => {
                    onToggle(dir.path);
                  }}
                >
                  {open ? "▾" : "▸"}
                </button>
              ) : (
                <span className="ws-tree-toggle" aria-hidden="true" />
              )}
              <button
                type="button"
                className="link"
                title={dir.path}
                aria-current={current === dir.path ? "page" : undefined}
                onClick={() => {
                  onOpen(dir.path);
                }}
              >
                {partLabel(dir.path)}
              </button>
            </div>
            {open && hasChildren ? (
              <Children
                agentId={agentId}
                path={dir.path}
                current={current}
                expanded={expanded}
                onToggle={onToggle}
                onOpen={onOpen}
              />
            ) : null}
          </li>
        );
      })}
      {more ? (
        <li>
          <small className="help">{NOTES.workspaceTreeMore}</small>
        </li>
      ) : null}
    </ul>
  );
}
