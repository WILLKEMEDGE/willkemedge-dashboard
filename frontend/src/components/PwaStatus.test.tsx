import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const sw = vi.hoisted(() => ({ needRefresh: false, setNeedRefresh: vi.fn(), update: vi.fn() }));
vi.mock("virtual:pwa-register/react", () => ({
  useRegisterSW: () => ({
    needRefresh: [sw.needRefresh, sw.setNeedRefresh],
    updateServiceWorker: sw.update,
  }),
}));

import PwaStatus from "./PwaStatus";

describe("PwaStatus", () => {
  beforeEach(() => {
    sw.needRefresh = false;
    sw.update.mockClear();
  });
  afterEach(() => vi.restoreAllMocks());

  it("says so while offline, and stops once back online", () => {
    const onLine = vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    render(<PwaStatus />);
    expect(screen.queryByText(/you're offline/i)).not.toBeInTheDocument();

    onLine.mockReturnValue(false);
    act(() => void window.dispatchEvent(new Event("offline")));
    expect(screen.getByText(/you're offline/i)).toBeInTheDocument();

    onLine.mockReturnValue(true);
    act(() => void window.dispatchEvent(new Event("online")));
    expect(screen.queryByText(/you're offline/i)).not.toBeInTheDocument();
  });

  it("updates only when the person asks", async () => {
    sw.needRefresh = true;
    render(<PwaStatus />);
    expect(sw.update).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Update" }));
    expect(sw.update).toHaveBeenCalledTimes(1);
  });
});
