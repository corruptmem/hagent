// This module is a separate chunk. Only `loadMath` imports it, with a
// dynamic import, so KaTeX, its CSS and its fonts stay out of the main
// bundle (TASK-250).
import katex from "katex";
import "katex/dist/katex.min.css";
import { MAX_TEX } from "./limits";

/**
 * The KaTeX HTML of one TeX expression, or null: then the caller shows
 * the source text. The input can come from a model or from sandbox code:
 *
 * - The trust check refuses each command that needs trust: `\href`,
 *   `\url`, `\includegraphics` and the `\html…` commands. The output
 *   then holds no link, no image and no attribute from the input. KaTeX
 *   shows a refused command as red text, so a refusal also shows the
 *   source.
 * - `throwOnError: true` and the catch turn each parse error into null.
 *   KaTeX then never shows its error text.
 * - `maxSize`, `maxExpand` and `MAX_TEX` bound the size of the output
 *   and the work of the macro expansion.
 */
export function renderTex(tex: string, display: boolean): string | null {
  if (tex.trim() === "" || tex.length > MAX_TEX) return null;
  const check = { refused: false };
  try {
    const html = katex.renderToString(tex, {
      displayMode: display,
      throwOnError: true,
      // The same as `trust: false`, but it records the refusal.
      trust: () => {
        check.refused = true;
        return false;
      },
      strict: "ignore",
      maxSize: 20,
      maxExpand: 1000,
      output: "htmlAndMathml",
    });
    return check.refused ? null : html;
  } catch {
    return null;
  }
}
