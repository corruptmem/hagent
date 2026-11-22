import { useState } from "react";
import type { SortOrder } from "../../api/types";
import { ancestors } from "./paths";

// The state hooks of the shared file explorer (task-49).

/**
 * The open nodes of the folder tree. A node is open when the person
 * opened it, or when it holds the open folder and the person did not
 * close it.
 */
export function useTreeState(path: string): {
  expanded: ReadonlySet<string>;
  toggle: (path: string) => void;
} {
  const [toggled, setToggled] = useState<ReadonlyMap<string, boolean>>(
    new Map(),
  );
  const expanded = new Set<string>();
  for (const p of ancestors(path))
    if (toggled.get(p) !== false) expanded.add(p);
  for (const [p, isOpen] of toggled) if (isOpen) expanded.add(p);
  return {
    expanded,
    toggle: (p) => {
      const next = new Map(toggled);
      next.set(p, !expanded.has(p));
      setToggled(next);
    },
  };
}

export interface SortState<S extends string> {
  sort: S;
  order: SortOrder;
}

/**
 * The sort of the open folder. A sort that the person chose applies to
 * the folder where they chose it; another folder starts with `initial`.
 * A new column sorts ascending when `ascFirst` says so, else descending.
 */
export function useFolderSort<S extends string>(
  path: string,
  initial: (path: string) => SortState<S>,
  ascFirst: (column: S) => boolean,
): [SortState<S>, (column: S) => void] {
  const [chosen, setChosen] = useState<
    (SortState<S> & { path: string }) | null
  >(null);
  const sort = chosen?.path === path ? chosen : initial(path);
  const choose = (column: S) => {
    const order: SortOrder =
      column === sort.sort
        ? sort.order === "asc"
          ? "desc"
          : "asc"
        : ascFirst(column)
          ? "asc"
          : "desc";
    setChosen({ path, sort: column, order });
  };
  return [sort, choose];
}
