// Path helpers of the workspace explorer (task-45). The generic helpers
// are in src/components/explorer/paths.ts.
import { baseName } from "../../components/explorer/paths";

/** The folder of the large tool results (docs/design.md section 13.6). */
export const RESULT_DIR = "tool-results";

/** True for the folder of one turn: tool-results/<turn ID>. */
export function isTurnFolder(path: string): boolean {
  const parts = path.split("/");
  return parts.length === 2 && parts[0] === RESULT_DIR;
}

/** The short name of a turn folder, for example "Turn 4f0c1a2b". */
export function turnLabel(name: string): string {
  return `Turn ${name.slice(0, 8)}`;
}

/** The name of a path part in the breadcrumbs and the tree. */
export function partLabel(path: string): string {
  return isTurnFolder(path) ? turnLabel(baseName(path)) : baseName(path);
}
