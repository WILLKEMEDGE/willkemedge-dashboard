import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { isChunkError, reloadOnMissingChunk } from "./chunkReload";

describe("reloadOnMissingChunk", () => {
  const reload = vi.fn();
  const fail = () => window.dispatchEvent(new Event("vite:preloadError", { cancelable: true }));

  beforeAll(() => reloadOnMissingChunk(reload));
  beforeEach(() => {
    sessionStorage.clear();
    reload.mockClear();
  });
  afterEach(() => vi.restoreAllMocks());

  it("reloads once, then lets the error show rather than looping", () => {
    fail();
    fail();
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("does not reload while offline", () => {
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    fail();
    expect(reload).not.toHaveBeenCalled();
  });
});

describe("isChunkError", () => {
  it("recognises Chrome's and Safari's wording, and nothing else", () => {
    expect(isChunkError(new Error("Failed to fetch dynamically imported module: https://x/a.js"))).toBe(true);
    expect(isChunkError(new Error("Importing a module script failed."))).toBe(true);
    expect(isChunkError(new Error("x is undefined"))).toBe(false);
  });
});
