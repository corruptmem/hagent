// A screen chunk that fails to load (TASK-185). The build names each chunk
// by a hash of its content. After an app update, a tab that is still open
// asks for the old names, and the app answers 404. One reload gets the new
// `index.html` and the new names. A flag in `sessionStorage` allows one
// reload only, so a chunk that is really missing does not reload the page
// again and again: the second failure shows the error of the screen.

/** The `sessionStorage` key of the reload flag. */
export const CHUNK_RELOAD_KEY = "hagent.chunk-reload";

function storage(win: Window): Storage | null {
  try {
    return win.sessionStorage;
  } catch {
    return null;
  }
}

/**
 * Wrap the import of a chunk. A successful load clears the flag. The first
 * failed load sets the flag and reloads the page; its promise then never
 * settles, so the screen shows its pending state until the reload. A
 * failure with the flag set (or with no storage) rejects as before.
 */
export function reloadOnChunkError<T>(
  load: () => Promise<T>,
  win: Window = window,
): () => Promise<T> {
  return () =>
    load().then(
      (module) => {
        storage(win)?.removeItem(CHUNK_RELOAD_KEY);
        return module;
      },
      (error: unknown) => {
        const store = storage(win);
        if (!store || store.getItem(CHUNK_RELOAD_KEY) != null) throw error;
        try {
          store.setItem(CHUNK_RELOAD_KEY, "1");
        } catch {
          throw error;
        }
        win.location.reload();
        return new Promise<T>(() => undefined);
      },
    );
}
