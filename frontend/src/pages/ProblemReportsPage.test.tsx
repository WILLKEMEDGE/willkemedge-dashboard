import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ProblemReport, ReportFilters } from "@/hooks/useProblemReports";

import ProblemReportsPage from "./ProblemReportsPage";

const create = vi.fn();
const triage = vi.fn();
const asked = vi.fn<(f: ReportFilters) => void>();
let me: { is_superuser: boolean };

const REPORT: ProblemReport = {
  id: 7, title: "Total is wrong", description: "It shows double.", area: "reports", area_display: "Reports & statements",
  severity: "urgent", severity_display: "Urgent", status: "new", status_display: "New", reply: "On it.",
  reported_by: 2, reported_by_name: "Owner Person", user_agent: "", created_at: "2026-12-30T08:00:00Z",
  updated_at: "2026-12-30T08:00:00Z", closed_at: null,
};
const PAGE = {
  results: [REPORT], next_before: null, counts: { new: 1, in_progress: 0, fixed: 0, declined: 0 },
  options: {
    area: [{ value: "reports", label: "Reports & statements" }, { value: "water", label: "Water" }],
    severity: [{ value: "urgent", label: "Urgent" }, { value: "normal", label: "Normal" }],
    status: [{ value: "new", label: "New" }, { value: "fixed", label: "Fixed" }],
    reporter: [{ value: "2", label: "Owner Person" }],
  },
};

vi.mock("react-hot-toast", () => ({ default: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/hooks/useAuth", () => ({ useAuth: () => ({ user: me }) }));
vi.mock("@/hooks/useProblemReports", () => ({
  useProblemReports: (f: ReportFilters) => {
    asked(f);
    return { data: { pages: [PAGE] }, isLoading: false, isError: false, hasNextPage: false };
  },
  useCreateReport: () => ({ mutateAsync: create, isPending: false }),
  useTriageReport: () => ({ mutateAsync: triage, isPending: false }),
}));

const show = (url = "/problems") =>
  render(<MemoryRouter initialEntries={[url]}><ProblemReportsPage /></MemoryRouter>);

beforeEach(() => {
  create.mockReset().mockResolvedValue({});
  triage.mockReset().mockResolvedValue({});
  asked.mockClear();
  me = { is_superuser: false };
});

describe("reporting a problem", () => {
  it("sends the report once every part is filled in", async () => {
    show("/problems?new=1");
    const send = screen.getByRole("button", { name: "Send report" });
    expect(send).toBeDisabled();
    await userEvent.type(screen.getByLabelText("What is wrong?"), "Wrong water bill");
    await userEvent.selectOptions(screen.getByLabelText("Where did you see it?"), "water");
    await userEvent.click(screen.getByRole("radio", { name: /Urgent/ }));
    await userEvent.type(screen.getByLabelText("What happened?"), "Billed twice");
    await userEvent.click(send);
    expect(create).toHaveBeenCalledWith({
      title: "Wrong water bill", area: "water", severity: "urgent", description: "Billed twice",
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("shows the reporter the reply, without the superadmin's tools", async () => {
    show();
    await userEvent.click(screen.getByRole("button", { name: /Total is wrong/ }));
    expect(screen.getByText("On it.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    expect(screen.queryByLabelText("Reported by")).toBeNull();
  });
});

describe("working through reports", () => {
  it("lets the superadmin set the status and reply", async () => {
    me = { is_superuser: true };
    show();
    await userEvent.click(screen.getByRole("button", { name: /Total is wrong/ }));
    await userEvent.selectOptions(screen.getByLabelText("Status", { selector: "select" }), "fixed");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(triage).toHaveBeenCalledWith({ id: 7, status: "fixed", reply: "On it." });
  });

  it("combines filters and clears them together", async () => {
    show();
    await userEvent.click(screen.getByRole("button", { name: /^Open ?\d/ }));
    await userEvent.selectOptions(screen.getByLabelText("Section"), "water");
    await userEvent.type(screen.getByLabelText("Search"), "meter");
    await waitFor(() => expect(asked).toHaveBeenLastCalledWith({ status: "open", area: "water", q: "meter" }));
    await userEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(asked).toHaveBeenLastCalledWith({});
  });
});
