import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import ActivityPage from "./ActivityPage";

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: { get } }));

let me: Record<string, unknown> = {};
vi.mock("@/hooks/useAuth", () => ({ useAuth: () => ({ user: me }) }));

const renderPage = (path = "/activity") =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[path]}>
        <ActivityPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );

beforeEach(() => {
  get.mockReset();
  get.mockImplementation(async (url: string) =>
    url === "/auth/login-audit/"
      ? {
          data: [
            {
              email: "staff@example.com",
              ip_address: "203.0.113.10",
              user_agent: "x",
              successful: false,
              attempted_at: "2027-01-02T11:39:29Z",
            },
          ],
        }
      : { data: { results: [], people: [], next: null } },
  );
});

describe("Activity Log sign-ins", () => {
  it("shows everyone's sign-ins on their own tab", async () => {
    me = { role: "owner", capabilities: ["view_activity"] };
    renderPage();
    expect(screen.getByLabelText("Search")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: "Sign-ins" }));

    expect(await screen.findByText("staff@example.com")).toBeInTheDocument();
    expect(screen.getByText("Failed")).toBeInTheDocument();
    expect(screen.queryByLabelText("Search")).not.toBeInTheDocument();
  });

  it("keeps the tab away from anyone without the activity log", () => {
    me = { role: "caretaker", capabilities: ["view_property"] };
    renderPage("/activity?tab=sign-ins");
    expect(screen.queryByRole("tab")).not.toBeInTheDocument();
    expect(get).not.toHaveBeenCalled();
  });
});
