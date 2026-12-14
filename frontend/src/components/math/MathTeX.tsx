import { useEffect, useMemo, useState } from "react";
import { MAX_TEX } from "./limits";
import { loadedMath, loadMath, type MathModule } from "./loadMath";

/**
 * One TeX expression of a Markdown text (TASK-250). It loads KaTeX when it
 * first shows. Until KaTeX loads, and for bad or over-long TeX, it shows
 * the source text as code. `source` is the text with its delimiters.
 */
export function MathTeX({
  tex,
  source,
  display,
}: {
  tex: string;
  source: string;
  display: boolean;
}) {
  const [module, setModule] = useState<MathModule | null>(loadedMath);
  const eligible = tex.length <= MAX_TEX;
  useEffect(() => {
    if (module || !eligible) return;
    let live = true;
    loadMath()
      .then((loaded) => {
        if (live) setModule(loaded);
      })
      .catch(() => {
        // The source stays when the chunk does not load.
      });
    return () => {
      live = false;
    };
  }, [module, eligible]);
  const html = useMemo(
    () => (module && eligible ? module.renderTex(tex, display) : null),
    [module, eligible, tex, display],
  );
  if (html === null) {
    return (
      <code
        className={display ? "md-math-source md-display" : "md-math-source"}
      >
        {source}
      </code>
    );
  }
  return (
    <span
      className={display ? "md-math md-display" : "md-math"}
      // The one HTML of the Markdown renderer: KaTeX output of `renderTex`,
      // with trust off and with size and expansion limits.
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}
