import type { Page } from "@playwright/test";

/**
 * Test doubles for the backend. Every `/api/**` request is intercepted:
 * specific endpoints get realistic fixtures, everything else falls back to an
 * empty list / object so pages render their normal (or empty) state without a
 * server.
 */

// The owner: every capability, as /auth/me/ reports it. Without a role or
// capabilities the app treats a user as read-only and hides the tools the
// journeys below exercise (register a tenant, email statements).
const USER = {
  id: 1, email: "owner@wilkem.test", username: "owner", first_name: "Wilson", last_name: "Osoro",
  role: "owner", is_superuser: false,
  capabilities: [
    "view_finance", "record_money", "forgive_money", "view_property", "manage_property",
    "record_water", "log_maintenance", "send_messages", "view_activity", "manage_users", "manage_messaging", "report_problems",
  ],
  buildings: [], access_expires_on: null,
};

const DASHBOARD = {
  kpis: {
    total_units: 67, occupied: 60, vacant: 7,
    total_arrears: 452350, collection_received: 320000, collection_expected: 691100,
    collection_percentage: 46, last_month_received: 300000,
  },
  income_trend: [
    { month: "Feb", amount: 280000 }, { month: "Mar", amount: 300000 },
    { month: "Apr", amount: 320000 },
  ],
  occupancy: { paid: 40, partial: 8, unpaid: 12, arrears: 5, vacant: 7 },
  buildings: [{ id: 1, name: "Wilkem Edge Apartments - Donholm", total: 8, occupied: 8, vacant: 0 }],
  recent_payments: [],
  alerts: [],
};

// Two tenants, one with an email address and one without: statements can only
// be sent to the first, and the UI has to say so rather than silently dropping
// the second from a batch.
const TENANTS = [
  {
    id: 1, full_name: "Mercy Murunga", first_name: "Mercy", last_name: "Murunga",
    phone: "+254700000001", email: "mercy.murunga@example.com", unit: 1, unit_label: "DON1A",
    building_name: "Wilkem Edge Apartments - Donholm", building_id: 1,
    monthly_rent: "12000.00", deposit_paid: "12000.00", status: "active",
    status_display: "Active", kyc_status: "verified", kyc_status_display: "Verified",
    balance: "0.00", payment_status: "paid", move_in_date: "2026-01-01",
    move_out_date: null, due_day: 5, is_billable: true,
  },
  {
    id: 2, full_name: "Peter Kimani", first_name: "Peter", last_name: "Kimani",
    phone: "+254700000002", email: "", unit: 2, unit_label: "DON1B",
    building_name: "Wilkem Edge Apartments - Donholm", building_id: 1,
    monthly_rent: "15000.00", deposit_paid: "15000.00", status: "active",
    status_display: "Active", kyc_status: "pending", kyc_status_display: "Pending Review",
    balance: "15000.00", payment_status: "in_arrears", move_in_date: "2026-02-01",
    move_out_date: null, due_day: 5, is_billable: true,
  },
];

const BUILDING = {
  id: 1, name: "Wilkem Edge Apartments - Donholm", property_type_display: "Residential",
  units: [
    { id: 1, label: "DON1A", classification_display: "Residential", monthly_rent: "12000.00", status: "occupied_paid", status_display: "Paid" },
    { id: 2, label: "DON1B", classification_display: "Residential", monthly_rent: "15000.00", status: "occupied_unpaid", status_display: "Unpaid" },
  ],
};

const CHANNEL = { on: false, server_allows: true, sending: false, changed_at: null, changed_by: null };
const SWITCHES = {
  channels: {
    sms: { ...CHANNEL, server_setting: "SMS_ENABLED" },
    email: { ...CHANNEL, server_setting: "TENANT_EMAIL_ENABLED" },
  },
  automatic_paused: true,
};

const PROBLEM_REPORTS = {
  results: [{
    id: 1, title: "The closing balance on a tenant's statement does not match the dashboard",
    description: "Opened the statement and the two totals differ.", area: "reports", area_display: "Reports & statements",
    severity: "urgent", severity_display: "Urgent", status: "in_progress", status_display: "Being fixed",
    reply: "Looking into it.", reported_by: 1, reported_by_name: "Wilson Osoro", user_agent: "",
    created_at: "2026-12-30T08:00:00Z", updated_at: "2026-12-30T08:00:00Z", closed_at: null,
  }],
  next_before: null,
  counts: { new: 0, in_progress: 1, fixed: 0, declined: 0 },
  options: {
    area: [{ value: "reports", label: "Reports & statements" }],
    severity: [{ value: "urgent", label: "Urgent" }, { value: "normal", label: "Normal" }, { value: "minor", label: "Minor" }],
    status: [
      { value: "new", label: "New" }, { value: "in_progress", label: "Being fixed" },
      { value: "fixed", label: "Fixed" }, { value: "declined", label: "Won't change" },
    ],
    reporter: [{ value: "1", label: "Wilson Osoro" }],
  },
};

export async function mockApi(page: Page) {
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace(/\/api/, "").replace(/\/$/, "");
    const method = route.request().method();

    const json = (body: unknown, status = 200) =>
      route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

    if (path === "/auth/login" && method === "POST") {
      return json({ access: "test-access", refresh: "test-refresh", user: USER });
    }
    if (path === "/auth/me") return json(USER);
    if (path === "/auth/logout") return json({});
    if (path === "/dashboard/summary") return json(DASHBOARD);
    if (path === "/tenants" && method === "GET") return json(TENANTS);
    if (path === "/tenants" && method === "POST") return json({ id: 3, ...TENANTS[0] }, 201);
    if (path === "/tenants/email-statements" && method === "POST") {
      return json({ sent: 1, failed: 0, total: 1, notifications: [] }, 201);
    }
    if (path.startsWith("/tenants/") && path.endsWith("/payment-history")) {
      return json({ total_paid: "120000.00", total_arrears: "0.00", payments: [], arrears: [] });
    }
    if (path.startsWith("/tenants/")) return json(TENANTS[0]);
    if (path === "/buildings/1") return json(BUILDING);
    if (path === "/buildings") return json(DASHBOARD.buildings.map((b) => ({ ...b, unit_count: b.total, occupied_count: b.occupied })));
    if (path === "/units") return json([]);
    if (path === "/manual-income") return json([]);
    if (path === "/notifications/switches") return json(SWITCHES);
    if (path === "/problem-reports") return json(PROBLEM_REPORTS);
    if (path === "/payments" && method === "POST") return json({ id: 1, amount: "12000.00" }, 201);

    // Default: empty list for collection endpoints, empty object otherwise.
    return json(path.endsWith("s") ? [] : {});
  });
}

/** Seed a logged-in session so authenticated pages load directly. */
export async function seedAuth(page: Page) {
  await page.addInitScript(() => {
    localStorage.setItem("wk_access", "test-access");
    localStorage.setItem("wk_refresh", "test-refresh");
    localStorage.setItem(
      "wk_user",
      JSON.stringify({ id: 1, email: "owner@wilkem.test", username: "owner", first_name: "Wilson", last_name: "Osoro" }),
    );
  });
}

/** True when the page has no horizontal overflow at the current viewport. */
export async function hasNoHorizontalScroll(page: Page): Promise<boolean> {
  return page.evaluate(() => {
    const el = document.documentElement;
    // Allow a 1px rounding tolerance.
    return el.scrollWidth <= el.clientWidth + 1;
  });
}
