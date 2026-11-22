import { NOTES } from "../../help";
import { baseName } from "./paths";

/** One folder of a tree level. `entries` counts the entries below it. */
export interface TreeDir {
  path: string;
  entries: number;
}

/** The folders of one tree level, or null while they load. `more` is true
 * when the first page of the folder did not hold all its folders. */
export type TreeLevel = { dirs: TreeDir[]; more: boolean } | null;

/**
 * Load the folders of one tree level. It is a React hook: the tree calls
 * it once in each open node. Pass the same function on each render.
 */
export type UseTreeLevel = (path: string) => TreeLevel;

interface TreeProps {
  current: string;
  expanded: ReadonlySet<string>;
  onToggle: (path: string) => void;
  onOpen: (path: string) => void;
  useLevel: UseTreeLevel;
  labelOf: (path: string) => string;
  /** The key of a path in `expanded`, and for the open folder. */
  keyOf: (path: string) => string;
}

/**
 * The folder tree of the file explorer (task-45, task-49). Each open node
 * loads its own folder through `useLevel`, so the tree never loads the
 * whole store or workspace. `rootLabel` names the top folder ("").
 */
export function FolderTree({
  rootLabel,
  labelOf = baseName,
  keyOf = (p: string) => p,
  ...props
}: Omit<TreeProps, "labelOf" | "keyOf"> & {
  rootLabel: string;
  labelOf?: (path: string) => string;
  keyOf?: (path: string) => string;
}) {
  const tree: TreeProps = { ...props, labelOf, keyOf };
  return (
    <nav className="ws-tree" aria-label="Folders">
      <ul>
        <li>
          <div className="ws-tree-row">
            <span className="ws-tree-toggle" aria-hidden="true" />
            <button
              type="button"
              className="link"
              aria-current={props.current === "" ? "page" : undefined}
              onClick={() => {
                props.onOpen("");
              }}
            >
              {rootLabel}
            </button>
          </div>
          <Children path="" {...tree} />
        </li>
      </ul>
    </nav>
  );
}

function Children({ path, ...tree }: TreeProps & { path: string }) {
  const { current, expanded, onToggle, onOpen, useLevel, labelOf, keyOf } =
    tree;
  const level = useLevel(path);
  if (!level || level.dirs.length === 0) return null;
  return (
    <ul>
      {level.dirs.map((dir, index) => {
        const open = expanded.has(keyOf(dir.path));
        const hasChildren = dir.entries > 0;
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
                aria-current={
                  keyOf(current) === keyOf(dir.path) ? "page" : undefined
                }
                onClick={() => {
                  onOpen(dir.path);
                }}
              >
                {labelOf(dir.path)}
              </button>
            </div>
            {open && hasChildren ? (
              <Children path={dir.path} {...tree} />
            ) : null}
          </li>
        );
      })}
      {level.more ? (
        <li>
          <small className="help">{NOTES.explorerTreeMore}</small>
        </li>
      ) : null}
    </ul>
  );
}
