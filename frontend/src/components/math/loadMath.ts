export type MathModule = typeof import("./katexRender");

let promise: Promise<MathModule> | null = null;
let loaded: MathModule | null = null;

/**
 * Loads the KaTeX chunk once (TASK-250). A failed load is not cached, so a
 * later maths text tries again.
 */
export function loadMath(): Promise<MathModule> {
  promise ??= import("./katexRender").then(
    (module) => {
      loaded = module;
      return module;
    },
    (error: unknown) => {
      promise = null;
      throw error;
    },
  );
  return promise;
}

/** The KaTeX chunk when it has loaded, else null. */
export function loadedMath(): MathModule | null {
  return loaded;
}
