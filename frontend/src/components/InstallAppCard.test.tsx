import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import { listenForInstallPrompt } from "@/lib/install";

import InstallAppCard from "./InstallAppCard";

describe("InstallAppCard", () => {
  beforeAll(() => listenForInstallPrompt());
  afterEach(() => vi.restoreAllMocks());

  it("gives iPhone users the Share steps", () => {
    vi.spyOn(navigator, "userAgent", "get").mockReturnValue("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)");
    render(<InstallAppCard />);
    expect(screen.getByText("Add to Home Screen")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /install app/i })).not.toBeInTheDocument();
  });

  it("shows the browser's prompt from the button, then hides once installed", async () => {
    render(<InstallAppCard />);
    const prompt = vi.fn().mockResolvedValue(undefined);
    const event = Object.assign(new Event("beforeinstallprompt"), {
      prompt,
      userChoice: Promise.resolve({ outcome: "accepted" }),
    });
    act(() => void window.dispatchEvent(event));
    await userEvent.click(screen.getByRole("button", { name: /install app/i }));
    expect(prompt).toHaveBeenCalledTimes(1);

    act(() => void window.dispatchEvent(new Event("appinstalled")));
    expect(screen.queryByText("Install the app")).not.toBeInTheDocument();
  });
});
