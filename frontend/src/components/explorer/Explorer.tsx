import { Fragment, type ReactNode } from "react";
import { NOTES } from "../../help";
import { TableWrap } from "../ui";
import type { SortState } from "./hooks";
import { ancestors, baseName } from "./paths";

// The shared parts of the file explorer (task-45, task-49): breadcrumbs,
// the open state of the tree, the sort state, the folder table and the
// "Load more" row. The workspace screen and the knowledge store view use
// them. The CSS classes keep the `ws-` prefix of the first explorer.

/** The place of an explorer: the open folder and the selected file. */
export interface ExplorerPlace {
  path: string;
  file: string | null;
}

export function Breadcrumbs({
  path,
  rootLabel,
  labelOf = baseName,
  onOpen,
}: {
  path: string;
  rootLabel: string;
  labelOf?: (path: string) => string;
  onOpen: (path: string) => void;
}) {
  const parts = ["", ...ancestors(path)];
  return (
    <nav className="ws-crumbs" aria-label="Breadcrumbs">
      <ol>
        {parts.map((p) => (
          <li key={p || "/"}>
            {p === path ? (
              <span aria-current="page">{p ? labelOf(p) : rootLabel}</span>
            ) : (
              <button
                type="button"
                className="link"
                onClick={() => {
                  onOpen(p);
                }}
              >
                {p ? labelOf(p) : rootLabel}
              </button>
            )}
          </li>
        ))}
      </ol>
    </nav>
  );
}

/** One column of the folder table. */
export interface Column<E, S extends string> {
  id: S;
  label: string;
  /** An explanation after the label, for example an `Explain`. */
  about?: ReactNode;
  className?: string;
  cell: (entry: E) => ReactNode;
}

/**
 * The open folder as a table with sortable columns. The server sorts, so
 * a click only calls `onSort`. `group` puts a header row before each
 * entry whose group differs from the entry before it.
 */
export function FolderTable<E, S extends string>({
  label = "Folder contents",
  columns,
  entries,
  sort,
  onSort,
  rowKey,
  isSelected,
  actions,
  group,
}: {
  label?: string;
  columns: Column<E, S>[];
  entries: E[];
  sort: SortState<S>;
  onSort: (column: S) => void;
  rowKey: (entry: E, index: number) => string;
  isSelected: (entry: E) => boolean;
  actions?: ((entry: E) => ReactNode) | undefined;
  group?:
    { key: (entry: E) => string; label: (entry: E) => ReactNode } | undefined;
}) {
  const span = columns.length + (actions ? 1 : 0);
  return (
    <TableWrap>
      <table className="data ws-table" aria-label={label}>
        <thead>
          <tr>
            {columns.map((c) => (
              <th
                key={c.id}
                aria-sort={
                  sort.sort === c.id
                    ? sort.order === "asc"
                      ? "ascending"
                      : "descending"
                    : undefined
                }
              >
                <button
                  type="button"
                  className="link"
                  onClick={() => {
                    onSort(c.id);
                  }}
                >
                  {c.label}
                  <span aria-hidden="true">
                    {sort.sort === c.id
                      ? sort.order === "asc"
                        ? " ▲"
                        : " ▼"
                      : ""}
                  </span>
                </button>
                {c.about}
              </th>
            ))}
            {actions ? (
              <th>
                <span className="visually-hidden">Actions</span>
              </th>
            ) : null}
          </tr>
        </thead>
        <tbody>
          {entries.map((entry, index) => {
            const previous = index > 0 ? entries[index - 1] : undefined;
            const header =
              group &&
              (previous === undefined ||
                group.key(entry) !== group.key(previous));
            return (
              <Fragment key={rowKey(entry, index)}>
                {header ? (
                  <tr className="ws-day">
                    <th colSpan={span} scope="colgroup">
                      {group.label(entry)}
                    </th>
                  </tr>
                ) : null}
                <tr className={isSelected(entry) ? "selected" : undefined}>
                  {columns.map((c) => (
                    <td key={c.id} className={c.className}>
                      {c.cell(entry)}
                    </td>
                  ))}
                  {actions ? <td>{actions(entry)}</td> : null}
                </tr>
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </TableWrap>
  );
}

/** The "Load more" row under a folder table with more pages. */
export function FolderPager({
  shown,
  count,
  loading,
  onMore,
}: {
  shown: number;
  count: number;
  loading: boolean;
  onMore: () => void;
}) {
  return (
    <div className="ws-more">
      <p className="help">{NOTES.explorerShown(`${shown} of ${count}`)}</p>
      <button
        type="button"
        disabled={loading}
        aria-busy={loading}
        onClick={onMore}
      >
        Load more
      </button>
    </div>
  );
}

/** The grid of the explorer: the tree, the folder and the preview. */
export function ExplorerLayout({
  tree,
  main,
  preview,
}: {
  tree: ReactNode;
  main: ReactNode;
  preview: ReactNode;
}) {
  return (
    <div className={preview ? "ws-explorer ws-has-preview" : "ws-explorer"}>
      {tree}
      <div className="ws-main">{main}</div>
      {preview ?? <p className="help ws-no-file">{NOTES.explorerNoFile}</p>}
    </div>
  );
}
