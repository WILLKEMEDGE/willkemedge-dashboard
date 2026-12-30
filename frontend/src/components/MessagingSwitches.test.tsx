import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ChannelStatus, MessagingSwitches } from "@/hooks/useMessagingSwitches";

import { MessagingOffNotice, MessagingSwitchesCard } from "./MessagingSwitches";

const mutateAsync = vi.fn();
let me: Record<string, unknown>;
let data: MessagingSwitches;

vi.mock("react-hot-toast", () => ({ default: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/hooks/useAuth", () => ({ useAuth: () => ({ user: me }) }));
vi.mock("@/hooks/useMessagingSwitches", () => ({
  useMessagingSwitches: () => ({ data, isLoading: false, isError: false, refetch: vi.fn() }),
  useSetMessagingSwitch: () => ({ mutateAsync, isPending: false }),
}));

const channel = (on: boolean, server_allows = true, server_setting = "SMS_ENABLED"): ChannelStatus =>
  ({ on, server_allows, server_setting, sending: on && server_allows, changed_at: null, changed_by: null });
const show = (ui: React.ReactNode) => render(<MemoryRouter>{ui}</MemoryRouter>);

beforeEach(() => {
  mutateAsync.mockReset().mockResolvedValue({});
  me = { is_superuser: false, capabilities: ["manage_messaging"] };
  data = { channels: { sms: channel(false), email: channel(true) }, automatic_paused: false };
});

describe("the SMS and email switches", () => {
  it("asks before turning a channel on, since tenants get real messages", async () => {
    show(<MessagingSwitchesCard />);
    await userEvent.click(screen.getByRole("switch", { name: "SMS" }));
    expect(mutateAsync).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Turn on" }));
    expect(mutateAsync).toHaveBeenCalledWith({ channel: "sms", on: true });
  });

  it("turns a channel off straight away", async () => {
    show(<MessagingSwitchesCard />);
    await userEvent.click(screen.getByRole("switch", { name: "Email to tenants" }));
    expect(mutateAsync).toHaveBeenCalledWith({ channel: "email", on: false });
  });

  it("cannot be turned on while the server has it locked, and says who to ask", () => {
    data.channels.sms = channel(false, false);
    show(<MessagingSwitchesCard />);
    expect(screen.getByRole("switch", { name: "SMS" })).toBeDisabled();
    expect(screen.getByText(/Locked by the superadmin/)).toBeInTheDocument();
    expect(screen.queryByText(/SMS_ENABLED/)).toBeNull();
  });

  it("tells the superadmin which setting unlocks it", () => {
    me = { is_superuser: true, capabilities: ["manage_messaging"] };
    data.channels.sms = channel(false, false);
    show(<MessagingSwitchesCard />);
    expect(screen.getByText(/SMS_ENABLED=true/)).toBeInTheDocument();
  });

  it("says when automatic messages are paused even with both on", () => {
    data = { channels: { sms: channel(true), email: channel(true) }, automatic_paused: true };
    show(<MessagingSwitchesCard />);
    expect(screen.getByText(/paused on the server/)).toBeInTheDocument();
  });
});

describe("the notice on Notifications", () => {
  it("names the channel that is off", () => {
    show(<MessagingOffNotice />);
    expect(screen.getByRole("status")).toHaveTextContent("SMS is off.");
  });

  it("stays away when both send", () => {
    data.channels.sms = channel(true);
    show(<MessagingOffNotice />);
    expect(screen.queryByRole("status")).toBeNull();
  });
});
