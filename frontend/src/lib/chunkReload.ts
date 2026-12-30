/**
 * Pages download on demand, so a tab left open across a deploy can ask for a
 * file that no longer exists. Reloading picks up the new version.
 */
const KEY = "wk_chunk_reload_at";
const COOLDOWN_MS = 30_000;

export function isChunkError(error: unknown): boolean {
  return (
    error instanceof Error &&
    /dynamically imported module|importing a module script failed|unable to preload css/i.test(error.message)
  );
}

export function reloadOnMissingChunk(reload: () => void = () => window.location.reload()): void {
  window.addEventListener("vite:preloadError", (event) => {
    // Offline, a reload cannot help; the page's error panel offers a retry.
    if (!navigator.onLine) return;
    try {
      // One attempt: if the reload did not fix it, show the error instead of looping.
      if (Date.now() - Number(sessionStorage.getItem(KEY) ?? 0) < COOLDOWN_MS) return;
      sessionStorage.setItem(KEY, String(Date.now()));
    } catch {
      return;
    }
    event.preventDefault();
    reload();
  });
}
