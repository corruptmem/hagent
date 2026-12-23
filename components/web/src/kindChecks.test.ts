/**
 * TASK-208.3: the shared UI never checks the kind of an agent.
 *
 * The test parses each source file outside the harness folders
 * (`src/harnesses/<kind>/`) and the test helpers (`src/test/`). It fails on a
 * kind check: a comparison or a `switch` of something named `kind` with
 * the kind of a harness, a `kind` property or JSX attribute with that
 * value. A shared component asks the harness descriptor instead (a
 * feature, a tab, a command or a definition field). The components of one
 * harness live in `src/harnesses/<kind>/` and may name their own kind.
 * It is the frontend form of `components/hagentd/tests/test_no_kind_checks.py`.
 *
 * Limits: the test reads the syntax, not the types. It does not find these
 * forms: `x["kind"] === "machine"`, `["machine"].includes(kind)`, a map keyed by
 * a kind name, or a kind in a variable with another name (`k`). It keys on
 * each property named `kind`, so a harness with a kind name such as "file"
 * or "agent" would also match unrelated values (`entry.kind === "file"`).
 */
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import ts from "typescript";
import { describe, expect, it } from "vitest";
import harnesses from "./test/fixtures/harnesses.json";

const SRC = import.meta.dirname;
/** The kinds of the harnesses: the fixture is equal to `GET api/harnesses`. */
const KINDS = new Set(harnesses.harnesses.map((h) => h.kind));
/**
 * Paths where a kind name is allowed: the folder of one harness
 * (`harnesses/<kind>/`) and the test helpers. The shared files at the top
 * of `harnesses/` (the split button, the creation frame, the registry and
 * the helpers) are not allowed.
 */
const ALLOWED = [/^harnesses\/[^/]+\//, /^test\//];

const COMPARE = new Set([
  ts.SyntaxKind.EqualsEqualsEqualsToken,
  ts.SyntaxKind.ExclamationEqualsEqualsToken,
  ts.SyntaxKind.EqualsEqualsToken,
  ts.SyntaxKind.ExclamationEqualsToken,
]);

/** True for `kind`, `x.kind`, `x?.kind` or a name that ends in "Kind". */
function isKind(node: ts.Node): boolean {
  if (ts.isParenthesizedExpression(node)) return isKind(node.expression);
  if (ts.isIdentifier(node)) return /^kind$|Kind$/.test(node.text);
  if (ts.isPropertyAccessExpression(node)) return node.name.text === "kind";
  return false;
}

function isKindName(node: ts.Node): boolean {
  return (
    (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) &&
    KINDS.has(node.text)
  );
}

function propertyName(node: ts.PropertyName | ts.JsxAttributeName): string {
  return ts.isIdentifier(node) || ts.isStringLiteral(node) ? node.text : "";
}

/** The lines of the kind checks in `text`. */
export function kindChecks(text: string, file = "file.tsx"): number[] {
  const source = ts.createSourceFile(
    file,
    text,
    ts.ScriptTarget.Latest,
    true,
    file.endsWith(".tsx") ? ts.ScriptKind.TSX : ts.ScriptKind.TS,
  );
  const lines: number[] = [];
  const mark = (node: ts.Node) => {
    lines.push(
      source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1,
    );
  };
  const visit = (node: ts.Node): void => {
    if (
      ts.isBinaryExpression(node) &&
      COMPARE.has(node.operatorToken.kind) &&
      ((isKind(node.left) && isKindName(node.right)) ||
        (isKind(node.right) && isKindName(node.left)))
    ) {
      mark(node);
    } else if (
      ts.isSwitchStatement(node) &&
      isKind(node.expression) &&
      node.caseBlock.clauses.some(
        (c) => ts.isCaseClause(c) && isKindName(c.expression),
      )
    ) {
      mark(node);
    } else if (
      ts.isPropertyAssignment(node) &&
      propertyName(node.name) === "kind" &&
      isKindName(node.initializer)
    ) {
      mark(node);
    } else if (
      ts.isJsxAttribute(node) &&
      propertyName(node.name) === "kind" &&
      node.initializer !== undefined &&
      isKindName(node.initializer)
    ) {
      mark(node);
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return lines;
}

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return sources(path);
    return /\.tsx?$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name)
      ? [path]
      : [];
  });
}

describe("kind checks (TASK-208.3)", () => {
  it("finds a kind check of each form", () => {
    const found = kindChecks(
      [
        'if (agent.definition.kind === "machine") run();',
        'const x = "machine" !== kind;',
        'switch (kind) { case "machine": break; }',
        'const c = { name: "goal", kind: "machine" };',
        'const e = <Box kind="machine" />;',
        'const ok = entry.kind === "dir" || trigger.deliver === "code";',
        "const ok2 = hasFeature(harness, 'inbox');",
      ].join("\n"),
    );
    expect(found).toEqual([1, 2, 3, 4, 5]);
  });

  it("the shared UI has no kind check outside the harness folders", () => {
    const found = sources(SRC).flatMap((path) => {
      const rel = relative(SRC, path).split("\\").join("/");
      if (ALLOWED.some((allowed) => allowed.test(rel))) return [];
      return kindChecks(readFileSync(path, "utf8"), rel).map(
        (line) => `${rel}:${String(line)}`,
      );
    });
    expect(found, "ask the harness descriptor, not the kind").toEqual([]);
  });
});
