import { describe, expect, it } from "vitest";

import type { TenantListItem } from "@/lib/types";

import { fillPlaceholders } from "./shared";

const tenant = {
  full_name: "Test Tenant", first_name: "Test", unit_label: "RB101", building_name: "Road Block",
  monthly_rent: "20000.00", balance: "8750.00", due_day: 5,
  pay_to: "M-Pesa Paybill 400222, Account 90290#RB101",
} as TenantListItem;

describe("fillPlaceholders", () => {
  it("shows the balance owed and where to pay it", () => {
    expect(fillPlaceholders("KES {balance} via {pay_to}", tenant)).toBe(
      "KES 8,750 via M-Pesa Paybill 400222, Account 90290#RB101",
    );
  });

  it("leaves a figure it was not given for the server to fill in", () => {
    const hidden = { ...tenant, balance: undefined, pay_to: undefined } as unknown as TenantListItem;
    expect(fillPlaceholders("KES {balance} via {pay_to}", hidden)).toBe("KES {balance} via {pay_to}");
  });
});
